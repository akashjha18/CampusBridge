import click
import mysql.connector
from flask.cli import with_appcontext
from werkzeug.security import generate_password_hash

from database import execute, query


def valid_email(email):
    return (3 <= len(email) <= 254 and email.count("@") == 1
            and all(email.split("@")) and not any(char.isspace() for char in email))


def replace_password(user_id, old_hash, new_password):
    return execute("""
        UPDATE users SET password = %s, session_version = session_version + 1
        WHERE user_id = %s AND password = %s AND active
    """, (generate_password_hash(new_password), user_id, old_hash))


@click.command("create-staff")
@click.option("--role", type=click.Choice(("admin", "teacher")), required=True)
@click.option("--name", required=True)
@click.option("--email", required=True)
@click.option("--department", required=True, help="An active department code.")
@click.password_option()
@with_appcontext
def create_staff(role, name, email, department, password):
    """Create a staff account with a verified department."""
    name, email = name.strip(), email.strip().lower()
    if not 1 <= len(name) <= 120 or not valid_email(email):
        raise click.ClickException("Enter a valid name and email address.")
    if not 8 <= len(password) <= 128:
        raise click.ClickException("Use a password between 8 and 128 characters.")
    if not query("SELECT code FROM departments WHERE code = %s AND active", (department,)):
        raise click.ClickException("Choose an active department.")
    try:
        execute("""INSERT INTO users (full_name, email, password, role, department, department_verified)
                   VALUES (%s, %s, %s, %s, %s, TRUE)""",
                (name, email, generate_password_hash(password), role, department))
    except mysql.connector.IntegrityError as error:
        raise click.ClickException("An account with this email already exists.") from error
    click.echo(f"Created {role} account for {email}.")
