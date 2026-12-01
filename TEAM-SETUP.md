# CampusBridge team handoff

Extract the entire ZIP on your Windows computer before running it. The archive includes the source, both MySQL databases, uploaded files, and local account credentials. Keep it within the project team.

## Run the project

1. Install 64-bit Python 3.12 and MySQL Server **8.4.9 or a newer MySQL 8.4 release**. Add Python to PATH or install the Windows Python launcher. The project starts the bundled database separately on port `43306`.
2. Double-click `Team-Start.cmd`. The first run creates a Python environment and installs the bundled dependencies offline.
3. Open `http://127.0.0.1:5000`. The local admin and teacher accounts are in `.campusconnect/local-staff-accounts.json`. Existing student accounts use their existing passwords.

For the preloaded presentation demo, run `.\Team-Start.cmd -Demo` from PowerShell and open `http://127.0.0.1:5001`. Use the accounts in `.campusconnect/submission-demo-accounts.json`. The demo has student, teacher, and admin accounts plus sample content.

If MySQL is installed in a different folder, pass its executable path.

```powershell
.\Team-Start.cmd -MySqlServer 'D:\MySQL\bin\mysqld.exe'
```

If a local service is already using port `43306`, choose another available port for the bundled database.

```powershell
$env:DB_PORT = '43307'
.\Team-Start.cmd
```

## Restore into another MySQL installation

`database-backup/campusconnect.sql` contains both application schemas as a logical MySQL dump. You can import it into a separate MySQL 8.4 instance with the MySQL client if you prefer that setup. Adjust `.env` to match the target connection and keep `uploads` and `.campusconnect/submission-demo-uploads` with the project.
