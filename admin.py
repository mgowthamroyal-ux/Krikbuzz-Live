"""Only the operator of this local server can grant admin through this script."""
import argparse
from server import database

def main():
    parser=argparse.ArgumentParser(description="Change the role of an existing local account.")
    parser.add_argument("email")
    parser.add_argument("role",choices=["fan","admin"])
    args=parser.parse_args()
    db=database()
    with db:
        result=db.execute("UPDATE users SET role=? WHERE email=?",(args.role,args.email.strip().lower()))
        if result.rowcount!=1:
            raise SystemExit("No matching account. Sign up through the website first.")
    db.close()
    print("Role updated. Sign out and in again to refresh the profile.")

if __name__=="__main__":
    main()
