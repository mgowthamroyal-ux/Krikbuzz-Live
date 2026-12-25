"""Grant a role in the configured Krikbuzz database. Run only as its operator."""
import argparse
import asyncio

from server import DATABASE_URL, DB_PATH
from storage import Database


async def set_role(email, role):
    db = Database(DATABASE_URL, DB_PATH)
    try:
        await db.open()
        async with db.transaction() as tx:
            result = await tx.execute("UPDATE users SET role=? WHERE email=?", (role, email.strip().lower()))
            if result.rowcount != 1:
                raise SystemExit("No matching account. Sign up through the website first.")
    finally:
        await db.close()


def main():
    parser = argparse.ArgumentParser(description="Change the role of an existing account.")
    parser.add_argument("email")
    parser.add_argument("role", choices=["fan", "admin"])
    args = parser.parse_args()
    asyncio.run(set_role(args.email, args.role))
    print("Role updated. Sign out and in again to refresh the profile.")


if __name__ == "__main__":
    main()
