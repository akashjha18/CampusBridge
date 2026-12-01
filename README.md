# CampusBridge

CampusBridge is a Flask and MySQL portal for study resources, question papers, student skill exchanges, lost property, teacher office hours, and campus announcements.

## Run locally

1. Create an empty MySQL database using the `utf8mb4` character set and a MySQL account with access to it. For an existing CampusBridge installation, use its current database and back it up before upgrading.
2. Copy `.env.example` to `.env` for a new installation. Set the database credentials and a random `SECRET_KEY`. Generate a secret with `python -c "import secrets; print(secrets.token_hex(32))"`.
3. Install the dependencies and initialize the schema.

   ```sh
   python -m pip install -r requirements.txt
   python -m flask --app app init-db
   python -m flask --app app run
   ```

4. Open `http://127.0.0.1:5000` and register. Set separate, private `TEACHER_CODE` and `ADMIN_CODE` values to enable code-protected registration for those roles. Clearing `ADMIN_CODE` disables new administrator registration while existing administrators can still sign in.

On Windows, run the launcher from the project root. Omit `-Initialize` on routine starts.

```powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\Start-CampusBridge.ps1 -Initialize
```

The launcher reuses a reachable MySQL instance. When `.campusconnect/my.ini` configures a project MySQL instance, the launcher can start it if its port is closed. Use `-MySqlServer` or `-MySqlConfig` to specify different paths. For a separate MySQL installation, start its configured service before running the launcher.

To set up the first staff accounts locally, use the commands below and enter passwords at the prompts.

```sh
python -m flask --app app create-staff --role admin --name "Campus Admin" --email admin@campus.example --department computer-science
python -m flask --app app create-staff --role teacher --name "Campus Teacher" --email teacher@campus.example --department computer-science
```

Students and teachers get access to restricted announcements after an administrator verifies their department under **Admin → Department requests**. Members with a pending change keep access to their verified department until the new one is approved. Changing or resetting a password signs that account out on all devices.

`init-db` can be rerun. It installs missing tables and adds new columns to existing CampusBridge tables. Existing study materials stay published and new submissions await approval on the admin page. Keep the `uploads` directory with the database when backing up or migrating an instance.

For Lost & Found, finders review requests on the claim history page. Contact details are shared with both parties after approval. Finders can reopen reports marked claimed before this workflow was added from **Your reports**.

New study resources and question papers require an active subject from **Admin → Academic catalog**. Archived subjects remain visible on existing uploads. A declined SkillSwap request can be sent again after 24 hours. Declines recorded before the upgrade can be retried immediately.

Removing an entry in the admin panel queues its attachments for deletion. Files referenced by another entry stay in place. To retry files temporarily locked by Windows or another process, run `python -m flask --app app cleanup-uploads`.

Set `PUBLIC_ORIGIN` to the application's base URL and configure `MAIL_HOST`, `MAIL_USER`, and `MAIL_PASSWORD` to deliver password reset email. For HTTPS deployments, set `COOKIE_SECURE=1` and configure `DB_SSL_CA` for certificate and hostname verification when using remote MySQL.

## Prepare and demonstrate the project

Create a separate MySQL database named `campusconnect_demo` with the `utf8mb4` character set. From a new PowerShell session in the project folder, run the commands below. The database and upload overrides apply to that session.

```powershell
$env:DB_NAME = 'campusconnect_demo'
$env:UPLOAD_FOLDER = Join-Path (Get-Location) '.campusconnect/demo-uploads'
$env:SECRET_KEY = python -c "import secrets; print(secrets.token_hex(32))"
$env:SESSION_COOKIE_NAME = 'campusconnect_demo_session'
python -m flask --app app init-db
python -m flask --app app seed-demo
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\Start-CampusBridge.ps1 -Port 5001
```

Open `http://127.0.0.1:5001`. Use the password entered at the seed prompt for the demo accounts.

1. Sign in as `learner@campusconnect.test`. Download the Data Structures practice notes, find the teacher's office hours, and open the workshop notification. Submit a new resource with the Data Structures subject, request the Python Basics skill, and request the blue pencil case using private identifying details.
2. Sign in as `teacher@campusconnect.test`. Add a second office-hours slot and confirm it appears in the teacher directory.
3. Sign in as `admin@campusconnect.test`. Open **Admin → Study resources**, review and approve the learner's upload, and publish an announcement.
4. Sign in as `partner@campusconnect.test`, the second student. Open SkillSwap to respond to the incoming request and Lost & Found claim history to approve the pencil case claim. Return to the learner account to check the approved resource, exchange, and claim status.

## Run regression tests

Use a MySQL account that can create and drop disposable databases. The integration tests use temporary schemas and upload directories.

```powershell
$env:CAMPUSCONNECT_RUN_INTEGRATION = '1'
python -m unittest discover -s tests -v
```

## Back up and rehearse a restore

1. Stop Flask to pause writes. Export the configured MySQL database with `mysqldump --single-transaction --no-tablespaces` and save the dump to a backup directory. Use the MySQL password prompt. Copy the configured uploads folder into the same backup directory before restarting Flask.
2. Create a separate, empty database for the restore. Import the SQL dump with the MySQL client and copy the backed-up uploads to a separate restored folder.
3. In a separate PowerShell session, set `DB_NAME` to the restored database, `UPLOAD_FOLDER` to the restored folder, and generate a fresh `SECRET_KEY`. Set a distinct `SESSION_COOKIE_NAME` before starting Flask on a different port.
4. Sign in with a restored account, confirm that its records are present, and download a restored attachment. Compare the downloaded bytes with the backup copy or compare their SHA-256 hashes.
