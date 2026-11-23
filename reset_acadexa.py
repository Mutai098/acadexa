from app import app, db
from werkzeug.security import generate_password_hash
from datetime import datetime
from getpass import getpass
from pathlib import Path

TABLES = [
    "applications", "assignment_claims", "assignment_earnings",
    "assignments", "lesson_earning_records", "messages",
    "password_resets", "payments", "sessions",
    "tutor_balance_adjustments", "users",
    "whatsapp_activation_codes", "withdrawals"
]

def main():
    with app.app_context():
        conn = db()
        cursor = conn._conn.cursor()

        try:
            cursor.execute("SELECT DATABASE()")
            database = cursor.fetchone()[0]
            print("Connected database:", database)

            if database != "acadexa_local":
                raise RuntimeError("Wrong database. Nothing changed.")

            print("\nEnter your new administrator details.")
            username = input("Admin username: ").strip()
            email = input("Admin email: ").strip()
            full_name = input("Admin full name: ").strip()
            password = getpass("New password (minimum 12 characters): ")
            confirm = getpass("Confirm password: ")

            if not username or not email or not full_name:
                raise ValueError("All account details are required.")
            if len(password) < 12:
                raise ValueError("Password must be at least 12 characters.")
            if password != confirm:
                raise ValueError("Passwords do not match.")

            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup = Path.cwd() / f"acadexa_local_backup_{stamp}.sql"

            print("\nCreating backup...")
            with backup.open("w", encoding="utf-8") as f:
                f.write("SET FOREIGN_KEY_CHECKS=0;\n")

                for table in ["app_settings"] + TABLES:
                    cursor.execute(f"SHOW CREATE TABLE `{table}`")
                    f.write("\n" + cursor.fetchone()[1] + ";\n")

                    cursor.execute(f"SELECT * FROM `{table}`")
                    rows = cursor.fetchall()
                    columns = [col[0] for col in cursor.description]

                    for row in rows:
                        names = ", ".join(f"`{c}`" for c in columns)
                        placeholders = ", ".join(["%s"] * len(columns))
                        sql = (
                            f"INSERT INTO `{table}` ({names}) "
                            f"VALUES ({placeholders})"
                        )
                        f.write(cursor.mogrify(sql, row) + ";\n")

                f.write("\nSET FOREIGN_KEY_CHECKS=1;\n")

            print("Backup saved:", backup)

            answer = input(
                "\nType RESET_ACADEXA to confirm clearing old test records: "
            ).strip()

            if answer != "RESET_ACADEXA":
                print("Cancelled. No database records were changed.")
                return

            cursor.execute("SET FOREIGN_KEY_CHECKS=0")

            try:
                print("\nClearing old test records...")
                for table in TABLES:
                    cursor.execute(f"DELETE FROM `{table}`")
                    print("Cleared:", table)

                conn.commit()

                cursor.execute("""
                    SELECT TABLE_NAME
                    FROM information_schema.COLUMNS
                    WHERE TABLE_SCHEMA = DATABASE()
                      AND EXTRA LIKE '%auto_increment%'
                """)
                auto_tables = {row[0] for row in cursor.fetchall()}

                print("\nResetting available ID counters...")
                for table in TABLES:
                    if table in auto_tables:
                        cursor.execute(
                            f"ALTER TABLE `{table}` AUTO_INCREMENT=1"
                        )

                print("\nCreating new administrator...")
                cursor.execute("""
                    INSERT INTO users (
                        username, email, password_hash, role, full_name,
                        is_active, is_approved, payment_status, created_at,
                        admin_security_question, admin_security_answer_hash
                    )
                    VALUES (%s, %s, %s, 'admin', %s, 1, 1, 'paid', %s, '', '')
                """, (
                    username,
                    email,
                    generate_password_hash(password),
                    full_name,
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                ))

                admin_id = cursor.lastrowid
                conn.commit()

                print("\nSUCCESS! Local Acadexa reset completed.")
                print("Database:", database)
                print("Admin ID:", admin_id)
                print("Admin username:", username)
                print("Admin email:", email)
                print("app_settings was preserved.")
                print("All database tables were preserved.")
                print("Backup:", backup)

            finally:
                cursor.execute("SET FOREIGN_KEY_CHECKS=1")

        finally:
            cursor.close()
            # Flask closes the database connection when the app context exits.

if __name__ == "__main__":
    main()
