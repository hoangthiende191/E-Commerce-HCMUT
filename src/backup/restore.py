import os
import subprocess
from pathlib import Path

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

def recovery():
    DB_HOST = os.getenv("DB_HOST")
    DB_PORT = os.getenv("DB_PORT", "5432")
    DB_USER = os.getenv("DB_USER")
    DB_PASSWORD = os.getenv("DB_PASSWORD")
    # Database used for recovery
    RECOVERY_DB = "hm-ecommerce-recovery"
    # Change this link
    BACKUP_FILE = ROOT / "backups" / "hm-ecommerce_20261210_203329.dump" 
    if not BACKUP_FILE.exists():
        raise FileNotFoundError(
            f"Backup file not found: {BACKUP_FILE}"
        )
    env = os.environ.copy()
    env["PGPASSWORD"] = DB_PASSWORD
    # Restore
    command = [
        "pg_restore",

        "-h", DB_HOST,
        "-p", DB_PORT,
        "-U", DB_USER,
        "-d", RECOVERY_DB,
        "--no-owner",
        "--no-acl",

        # Backup file
        str(BACKUP_FILE)
    ]


    print("=" * 50)
    print("DATABASE RECOVERY")
    print("=" * 50)

    print(f"Backup       : {BACKUP_FILE}")
    print(f"Recovery DB  : {RECOVERY_DB}")


    result = subprocess.run(command, env=env, capture_output=True, text=True)
    errors = [line for line in result.stderr.splitlines()
                if line.startswith("pg_restore: error:") and "transaction_timeout" not in line]

    if result.returncode != 0 and errors:
        print(result.stderr)
        print("\nRecovery failed.")
    else:
        print("\nRecovery completed successfully.")

if __name__ == "__main__":
    recovery()