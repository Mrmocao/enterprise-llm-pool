"""Create or rotate a local dashboard user; passwords are read interactively."""
import argparse
import getpass
import sys
from .auth import rotate_password, save_user
from .main import migrate

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    action=parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--role",choices=("admin","viewer"))
    action.add_argument("--password-only",action="store_true",help="仅轮换当前库中已有账号的密码")
    parser.add_argument("--studio",default="")
    parser.add_argument("--password-stdin",action="store_true",help="从标准输入读取一行密码，适用于密钥管理器")
    args=parser.parse_args()
    if args.password_stdin:
        if sys.stdin.isatty():
            parser.error("--password-stdin 需要管道输入，交互操作请省略此选项")
        password=sys.stdin.readline().rstrip("\r\n")
    else:
        password=getpass.getpass("Password (12+ characters): ")
        if password!=getpass.getpass("Confirm password: "):
            parser.error("passwords differ")
    try:
        if args.password_only:
            rotate_password(args.username,password)
        else:
            migrate()
            save_user(args.username,password,args.role,args.studio,replace=True)
    except ValueError as exc:
        parser.error(str(exc))
    print("账号已保存，旧会话已注销。")

