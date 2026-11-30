"""Run once per minute as the CentOS deployment user (Python 3.8+)."""
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import subprocess
import sys
import time

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "runtime" / "online-update"
STATE = DATA / "state.json"
COMPOSE = ["docker", "compose", "--project-directory", str(BASE), "-f", str(BASE / "compose.yml")]
OFFICIAL = {"https://github.com/Mrmocao/enterprise-llm-pool",
            "git@github.com:Mrmocao/enterprise-llm-pool",
            "ssh://git@github.com/Mrmocao/enterprise-llm-pool"}
REVISION = 'org.opencontainers.image.revision'


def run(*args, payload=None, timeout=180, capture=True):
    result = subprocess.run(args, cwd=BASE, input=payload, text=True, check=True,
                            stdout=subprocess.PIPE if capture else None, timeout=timeout)
    return (result.stdout or "").strip()


def save(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value), encoding="utf-8")
    os.replace(temp, path)


def report(state, message):
    state.update(message=message, seen=int(time.time()))
    save(STATE, state)
    run(*COMPOSE, "exec", "-T", "web", "python", "-m", "hg.updates", "publish",
        payload=json.dumps({k: state[k] for k in ("seen", "message", "current", "latest", "checked", "installing", "latest_version") if k in state}))


def image(service):
    container = run(*COMPOSE, "ps", "-q", service)
    return run("docker", "inspect", "-f", "{{.Image}}", container)


def protect_checkout():
    origin = run("git", "remote", "get-url", "origin")
    if origin.endswith(".git"):
        origin = origin[:-4]
    if origin not in OFFICIAL or run("git", "rev-parse", "--abbrev-ref", "HEAD") != "main":
        raise ValueError("请使用项目官方 GitHub 仓库的 main 分支")
    if run("git", "status", "--porcelain", "--untracked-files=normal", "--", "."):
        raise ValueError("中控台目录有本地改动，请先处理再更新")


def rollback(state):
    old = state["pending"]
    cmd = ["docker", "compose", "--project-directory", str(BASE), "-p", old["project"],
           "-f", str(DATA / "previous.yml"), "-f", str(DATA / "images.json")]
    run(*cmd, "up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "150",
        "web", "worker", timeout=240)
    del state["pending"]
    state.update(rolled_back=True, installing=False)
    save(STATE, state)


def health_mode():
    probe = ("import json, urllib.request; "
             "r=json.load(urllib.request.urlopen('http://127.0.0.1:60287/health',timeout=5)); "
             "print(r['status'],r['storage'])")
    return run(*COMPOSE, "exec", "-T", "web", "python", "-c", probe)


def install(state, target):
    run("git", "merge-base", "--is-ancestor", "HEAD", target)
    container = run(*COMPOSE, "ps", "-q", "web")
    project = run("docker", "inspect", "-f", '{{index .Config.Labels "com.docker.compose.project"}}', container)
    # On a retry after rollback the checkout may already contain the newer compose file.
    if state.get("snapshot_image") != image("web") or not (DATA / "previous.yml").exists():
        shutil.copyfile(BASE / "compose.yml", DATA / "previous.yml")
        state["snapshot_image"] = image("web")
        save(STATE, state)
    previous_mode = health_mode()
    services = {}
    for service in ("web", "worker"):
        previous = "hg-update-backup/{}-{}:previous".format(project, service)
        run("docker", "tag", image(service), previous)
        services[service] = {"image": previous}
    save(DATA / "images.json", {"services": services})
    run("git", "merge", "--ff-only", target)
    os.environ["HG_BUILD_REVISION"] = target
    run(*COMPOSE, "build", "web", "worker", timeout=1800, capture=False)
    state["pending"] = {"project": project}
    save(STATE, state)
    run(*COMPOSE, "up", "-d", "--no-build", "--wait", "--wait-timeout", "150", "web", "worker", timeout=240)
    for service in ("web", "worker"):
        if revision(service) != target:
            raise ValueError("新容器的构建提交与目标不一致")
    if health_mode() != previous_mode:
        raise ValueError("升级后的数据库模式与原实例不一致")
    state.update(current=target, installing=False, rolled_back=False, failed="")
    del state["pending"]
    save(STATE, state)


def revision(service):
    label = run("docker", "image", "inspect", "-f", '{{index .Config.Labels "' + REVISION + '"}}', image(service))
    return label if re.fullmatch("[0-9a-f]{40}", label) else ""


def tick(state):
    if "pending" in state:
        rollback(state)
        state["rolled_back"] = True
        report(state, "上次更新中断，已恢复之前的镜像")
    state["installing"] = False
    c = json.loads(run(*COMPOSE, "exec", "-T", "web", "python", "-m", "hg.updates", "controls"))
    protect_checkout()
    state["current"] = revision("web")
    request = c["install"] or {}
    manual = bool(request) and request["id"] != state.get("handled")
    due = time.time() - state.get("checked", 0) >= 300
    if due or manual or c["check"] != state.get("check"):
        run("git", "fetch", "--no-tags", "origin", "refs/heads/main")
        target = run("git", "rev-parse", "FETCH_HEAD^{commit}")
        page = run("git", "show", target + ":hengguan/web/index.html")
        version = re.search(r'name="application-version" content="([0-9.]+)"', page)
        state["latest_version"] = version.group(1) if version else ""
        state.update(latest=target, checked=int(time.time()), check=c["check"])
    target = state["latest"]
    if manual:
        state["handled"] = request["id"]
        if target != request["target"]:
            report(state, "远端版本已变化，请重新查看并确认更新")
            return
    if target == state["current"]:
        report(state, "已是最新版本")
    elif manual or (c["auto"] and state.get("failed") != target):
        state.update(failed=target, installing=True)
        report(state, "正在下载、构建并重启服务")
        install(state, target)
        report(state, "更新完成，Web 和 worker 已启动")
    else:
        message = "上次安装失败，请检查宿主机日志后重试" if state.get("failed") == target else "有新提交可安装"
        report(state, message)


def enable():
    """Install one per-checkout cron entry for the current deployment account."""
    protect_checkout()
    root = str(BASE)
    if any(ch in root for ch in ("%","\n","\r")):
        raise ValueError("部署目录不能包含换行或百分号")
    # A successful first run checks access to the running Web and the private repository.
    result = main()
    if result:
        return result
    python = shlex.quote(sys.executable)
    script = shlex.quote(str(Path(__file__).resolve()))
    log = shlex.quote(str(DATA / "updater.log"))
    entry = f"* * * * * {python} {script} >> {log} 2>&1"
    old = subprocess.run(["crontab", "-l"], text=True, capture_output=True,
                         env={**os.environ, "LC_ALL": "C"})
    if old.returncode and not (old.returncode == 1 and "no crontab for" in old.stderr):
        raise RuntimeError("无法读取现有 crontab，请检查 cronie 和用户权限")
    if entry not in old.stdout.splitlines():
        run("crontab", "-", payload=old.stdout.rstrip("\n") + "\n" + entry + "\n")
    print("宿主机更新任务已启用。管理员可在「版本与更新」开启自动更新。")
    return 0


def main():
    import fcntl
    os.umask(0o077)
    os.environ["GIT_TERMINAL_PROMPT"] = "0"
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        state = json.loads(STATE.read_text()) if STATE.exists() else {}
        try:
            tick(state)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(exc, file=sys.stderr)
            state["installing"] = False
            msg = str(exc) if isinstance(exc, ValueError) else "更新检查或部署失败，请查看宿主机日志"
            if "pending" in state:
                rollback(state)
                state["rolled_back"] = True
                msg = "新版本启动未完成，已恢复之前的镜像"
            report(state, msg)
            return 1
    return 0


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ['--enable']):
        sys.exit('usage: online-update.py [--enable]')
    sys.exit(enable() if sys.argv[1:] else main())
