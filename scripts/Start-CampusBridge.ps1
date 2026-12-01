[CmdletBinding()]
param(
    [ValidateRange(1, 65535)]
    [int]$Port = 5000,
    [string]$Python = 'python',
    [string]$MySqlServer = 'C:/Program Files/MySQL/MySQL Server 8.4/bin/mysqld.exe',
    [string]$MySqlConfig,
    [switch]$Portable,
    [switch]$Demo,
    [switch]$Initialize
)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$runtime = Join-Path $project '.campusconnect'
if (-not $MySqlConfig) {
    $MySqlConfig = Join-Path $runtime 'my.ini'
}
Push-Location -LiteralPath $project
try {
    if (-not (Test-Path -LiteralPath '.env' -PathType Leaf)) {
        throw 'Copy .env.example to .env and configure the application and database first.'
    }

    if ($Portable) {
        $dataDirectory = Join-Path $runtime 'mysql'
        if (-not (Test-Path -LiteralPath (Join-Path $dataDirectory 'mysql.ibd') -PathType Leaf)) {
            throw 'The bundled MySQL data is missing. Extract the entire team ZIP before starting.'
        }
        $env:CAMPUSCONNECT_EXPECTED_DATADIR = (Resolve-Path -LiteralPath $dataDirectory).Path
        $env:DB_HOST = '127.0.0.1'
        $databasePort = & $Python -c "import os; from dotenv import load_dotenv; load_dotenv('.env'); print(int(os.getenv('DB_PORT', '43306')))"
        if ($LASTEXITCODE -ne 0 -or $databasePort -notmatch '^\d+$' -or [int]$databasePort -notin (1..65535)) {
            throw 'The project database port is invalid.'
        }
        $env:DB_PORT = "$databasePort"
        $MySqlConfig = Join-Path $runtime 'portable-my.ini'
        $portablePath = $env:CAMPUSCONNECT_EXPECTED_DATADIR.Replace('\', '/')
        $configText = "[mysqld]`ndatadir=`"$portablePath`"`nport=$databasePort`nbind-address=127.0.0.1`nmysqlx=OFF`n"
        [IO.File]::WriteAllText($MySqlConfig, $configText, [Text.UTF8Encoding]::new($false))
    }

    if ($Demo) {
        if (-not $PSBoundParameters.ContainsKey('Port')) { $Port = 5001 }
        $env:DB_NAME = 'campusconnect_demo_submission'
        $env:UPLOAD_FOLDER = Join-Path $runtime 'submission-demo-uploads'
        $env:SESSION_COOKIE_NAME = 'campusconnect_submission_session'
        $env:SECRET_KEY = & $Python -c "import secrets; print(secrets.token_hex(32))"
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the demo session key.' }
    }

    # Resolve the same host, credentials and schema that Flask will use.
    $probe = @'
import os
import socket
import sys
from pathlib import Path
from dotenv import load_dotenv
from mysql.connector import Error
from database import connect

load_dotenv(".env")
try:
    with connect() as connection:
        expected = os.getenv("CAMPUSCONNECT_EXPECTED_DATADIR")
        if expected:
            with connection.cursor(buffered=True) as cursor:
                cursor.execute("SELECT @@datadir")
                if Path(cursor.fetchone()[0]).resolve() != Path(expected).resolve():
                    sys.exit(4)
except Error:
    try:
        with socket.create_connection((os.getenv("DB_HOST", "localhost"), int(os.getenv("DB_PORT", "3306"))), timeout=1):
            pass
    except OSError:
        sys.exit(2)
    sys.exit(3)
'@
    $probe | & $Python -
    $databaseStatus = $LASTEXITCODE
    if ($databaseStatus -eq 2 -and (Test-Path -LiteralPath $MySqlConfig -PathType Leaf)) {
        if (-not (Test-Path -LiteralPath $MySqlServer -PathType Leaf)) {
            throw 'MySQL was not found. Pass the path to mysqld.exe with -MySqlServer.'
        }
        $configPath = (Resolve-Path -LiteralPath $MySqlConfig).Path
        $logDirectory = Split-Path -Parent $configPath
        $mysqlArguments = @('--defaults-file="{0}"' -f $configPath)
        $mysqlArguments += '--console'
        $mysqlProcess = Start-Process -FilePath $MySqlServer -ArgumentList $mysqlArguments -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput (Join-Path $logDirectory 'mysql-start.out.log') `
            -RedirectStandardError (Join-Path $logDirectory 'mysql-start.err.log')
        for ($attempt = 0; $attempt -lt 12; $attempt++) {
            Start-Sleep -Seconds 1
            $probe | & $Python -
            $databaseStatus = $LASTEXITCODE
            if ($databaseStatus -eq 0 -or $mysqlProcess.HasExited) { break }
        }
    }
    if ($databaseStatus -ne 0) {
        if ($Portable -and $databaseStatus -in (3, 4)) {
            throw 'The database port is already in use or the bundled database credentials were rejected. To try a free port, set DB_PORT before launching.'
        }
        throw 'Flask could not connect to the configured database. Check .env, MySQL, and any startup logs in .campusconnect.'
    }

    if ($Initialize) {
        & $Python -m flask --app app init-db
        if ($LASTEXITCODE -ne 0) { throw 'CampusBridge schema initialization failed.' }
    }
    & $Python -m flask --app app run --host 127.0.0.1 --port $Port --no-reload
    if ($LASTEXITCODE -ne 0) { throw 'Flask could not start. Check whether the port is already in use.' }
}
finally {
    Pop-Location
}
