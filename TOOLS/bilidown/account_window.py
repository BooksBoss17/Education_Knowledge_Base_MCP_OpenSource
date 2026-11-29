"""Open the public BiliDown account and workspace controls for a human operator."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tkinter as tk
from tkinter import ttk

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bilidown import account, backend


def open_window(workspace, selected):
    root = tk.Tk()
    root.title("教学视频 · 本机工作区")
    root.minsize(460, 360)
    tabs = ttk.Notebook(root)
    tabs.pack(fill="both", expand=True, padx=16, pady=16)
    login, downloads, preferences = (ttk.Frame(tabs, padding=14) for _ in range(3))
    for panel, title in ((login, "账号"), (downloads, "下载任务"), (preferences, "设置")):
        tabs.add(panel, text=title)
    tabs.select({"login": login, "download": downloads, "settings": preferences}[selected])
    pool = ThreadPoolExecutor(max_workers=1)
    status = tk.StringVar(value="已保存本机登录" if (account.profile() / "login.dpapi").is_file() else "未登录")
    ttk.Label(login, textvariable=status).pack()
    qr = ttk.Label(login)
    qr.pack(pady=10)
    session = 0

    def background(call, on_success, generation):
        future = pool.submit(call)
        def collect():
            if generation != session:
                return
            if not future.done():
                root.after(100, collect)
                return
            try:
                value = future.result()
            except Exception as error:
                qr.configure(image="")
                status.set("登录请求失败，错误 " + str(getattr(error, "code", type(error).__name__)))
            else:
                on_success(value)
        root.after(100, collect)

    def start():
        nonlocal session
        session += 1
        current = session
        status.set("正在加载登录二维码")
        def show(result):
            key, image = result
            qr.image = tk.PhotoImage(data=image.partition(",")[2])
            qr.configure(image=qr.image)
            def poll():
                if current == session:
                    background(lambda: account.qr_poll(key), update, current)
            def update(state):
                status.set({"WAIT_SCAN":"请在哔哩哔哩 App 扫码","WAIT_CONFIRM":"请在手机上确认",
                    "SIGNED_IN":"登录成功，凭据已保存在本机","EXPIRED":"二维码已过期"}[state])
                if state in ("WAIT_SCAN", "WAIT_CONFIRM"):
                    root.after(1800, poll)
                else:
                    qr.configure(image="")
            update("WAIT_SCAN")
        background(account.qr_new, show, current)

    ttk.Button(login, text="生成登录二维码", command=start).pack()
    rows = ttk.Treeview(downloads, columns=("state", "id"), show="headings")
    rows.heading("state", text="状态")
    rows.heading("id", text="下载任务")
    rows.pack(fill="both", expand=True)
    def refresh():
        for item in rows.get_children():
            rows.delete(item)
        for item in backend.command(workspace, "list"):
            rows.insert("", "end", values=(item["state"], item["job_id"]))
    ttk.Button(downloads, text="刷新", command=refresh).pack(pady=6)
    refresh()

    options = backend.options(workspace)
    ttk.Label(preferences, text="传输方式").pack(anchor="w")
    transport = tk.StringVar(value=options["transport"])
    ttk.Combobox(preferences, state="readonly", values=("aria2", "https"), textvariable=transport).pack(anchor="w")
    ttk.Label(preferences, text=options["output"], wraplength=390).pack(anchor="w", pady=12)
    def save_settings():
        backend.settings(workspace, options["height"], transport.get())
        saved.set("设置已保存")
    ttk.Button(preferences, text="保存", command=save_settings).pack(anchor="w")
    saved = tk.StringVar()
    ttk.Label(preferences, textvariable=saved).pack(anchor="w")
    try:
        root.mainloop()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--tab", choices=("login", "download", "settings"), required=True)
    args = parser.parse_args()
    open_window(args.workspace.resolve(strict=True), args.tab)

