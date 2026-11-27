"""Create or rotate a local dashboard user; passwords are read interactively."""
import argparse
import getpass
from .auth import save_user
from .main import migrate

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    parser.add_argument("--role",choices=("admin","viewer"),required=True)
    parser.add_argument("--studio",default="")
    args=parser.parse_args()
    password=getpass.getpass("Password (12+ characters): ")
    if password!=getpass.getpass("Confirm password: "):
        parser.error("passwords differ")
    migrate()
    save_user(args.username,password,args.role,args.studio,replace=True)
    print("账号已保存，旧会话已注销。")

