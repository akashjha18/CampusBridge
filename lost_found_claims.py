from database import db, notify


def lock_report(cursor, item_id):
    cursor.execute("""SELECT item_type, title, reported_by, status, verify_answer
                      FROM lost_found_items WHERE item_id = %s FOR UPDATE""", (item_id,))
    return cursor.fetchone()


def return_report(item_id, reporter_id=None, expected_claim_id=None):
    with db.cursor(dictionary=True, buffered=True) as cursor:
        report = lock_report(cursor, item_id)
        if not report or (reporter_id is not None and report["reported_by"] != reporter_id):
            return "This report is unavailable."
        if report["status"] == "claim_pending":
            return "Approve or reject the pending claim before marking this item returned."
        if report["status"] == "returned":
            return "This item is already marked returned."

        cursor.execute("""SELECT claim_id, claimed_by FROM lost_found_claims
                          WHERE item_id = %s AND status = 'approved' FOR UPDATE""", (item_id,))
        claim = cursor.fetchone()
        if reporter_id is not None and expected_claim_id != (claim["claim_id"] if claim else None):
            return "The claim changed. Review its current status before marking it returned."

        cursor.execute("UPDATE lost_found_items SET status = 'returned' WHERE item_id = %s", (item_id,))
        if claim:
            cursor.execute("""UPDATE lost_found_claims SET status = 'returned', closed_at = CURRENT_TIMESTAMP
                              WHERE claim_id = %s""", (claim["claim_id"],))
            notify(cursor, claim["claimed_by"], f"{report['title']} was marked returned.", "lost_found_claims")
    db.commit()
    return None
