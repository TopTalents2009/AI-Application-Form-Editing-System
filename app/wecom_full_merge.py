"""本地聊天读盘+去重放到独立子进程，主服务只收心跳和结果。"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import pickle
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_CREATE_NO_WINDOW = 0x08000000


def _i(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def atomic_write_json(path: str | Path, payload: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def read_progress_file(path: str | Path) -> dict:
    path = Path(path)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def scan_fields_from_progress(info: dict | None) -> dict:
    """把子进程心跳转成推荐扫描进度字段。"""
    p = info if isinstance(info, dict) else {}
    return {
        "mergeStep": str(p.get("step") or ""),
        "mergeReplicaDone": _i(p.get("replicaDone")),
        "mergeReplicaTotal": _i(p.get("replicaTotal")),
        "mergeReplicaLabel": str(p.get("replicaLabel") or ""),
        "mergePulled": _i(p.get("pulled")),
        "mergeFused": _i(p.get("fused")),
        "mergeFusedTotal": _i(p.get("fusedTotal")),
        "mergeElapsedSec": _i(p.get("elapsedSec")),
        "mergeHint": str(p.get("hint") or ""),
        "mergeWaitKind": str(p.get("waitKind") or ""),
        "mergeQueueAhead": _i(p.get("queueAhead")),
    }


class ProgressSink:
    def __init__(self, path: str | Path | None, on_progress=None):
        self.path = Path(path) if path else None
        self.on_progress = on_progress
        self.t0 = time.time()
        self.lock = threading.Lock()
        self.cur: dict = {"step": "start", "hint": "正在准备全量合并"}
        self.stop = threading.Event()
        self.th = threading.Thread(target=self._tick, name="wecom-merge-hb", daemon=True)
        if self.path is not None or on_progress:
            self.th.start()

    def _tick(self):
        while not self.stop.wait(0.8):
            self.flush()

    def update(self, **fields) -> None:
        with self.lock:
            for k, v in fields.items():
                if v is not None:
                    self.cur[k] = v
        self.flush()

    def snapshot(self) -> dict:
        with self.lock:
            payload = dict(self.cur)
        payload["elapsedSec"] = int(time.time() - self.t0)
        return payload

    def flush(self) -> None:
        payload = self.snapshot()
        if self.path is not None:
            try:
                atomic_write_json(self.path, payload)
            except Exception:
                pass
        cb = self.on_progress
        if cb:
            try:
                cb(payload)
            except Exception:
                pass

    def close(self) -> None:
        self.stop.set()
        if self.th.is_alive():
            self.th.join(1.5)
        self.flush()


def _bind_data_root(data_root: str) -> None:
    root = str(data_root or "").strip()
    if not root:
        return
    from . import wecom_local as L
    target = Path(root)
    L.data_root = lambda: target  # type: ignore[method-assign]


def exclusive_full_merge_sync(
    session_id: str,
    *,
    source_id: str = "",
    start_date: str = "",
    end_date: str = "",
    progress_path: str = "",
    on_progress=None,
    data_root: str = "",
) -> dict:
    """同步读各电脑全量聊天并去重。给子进程和单测用。"""
    return merge_local_sync(
        session_id,
        mode="full",
        source_id=source_id,
        start_date=start_date,
        end_date=end_date,
        progress_path=progress_path,
        on_progress=on_progress,
        data_root=data_root,
    )


def merge_local_sync(
    session_id: str,
    *,
    mode: str = "full",
    source_id: str = "",
    start_date: str = "",
    end_date: str = "",
    after_cursor: str = "",
    q: str = "",
    message_id: int = 0,
    offset: int = 0,
    limit: int = 80,
    tail: bool = False,
    from_end: int = 0,
    around_id: str = "",
    around_time: str = "",
    progress_path: str = "",
    on_progress=None,
    data_root: str = "",
) -> dict:
    """只读本地副本。全量 / 停点后增量 / 翻页 / 搜索 / 附件名。"""
    from . import wecom_local as L
    from .wecom_client import (
        _normalize_msg,
        find_message_index,
        merge_messages,
        page_from_merged,
        source_label,
    )
    from .wecom_local import better_session_name

    cid = str(session_id or "").strip()
    mode = str(mode or "full").strip().lower()
    if mode not in ("full", "after_cursor", "page", "search", "filename"):
        raise ValueError("未知合并方式")
    if not cid:
        raise ValueError("缺少 session_id")
    orig_root = None
    if data_root:
        orig_root = L.data_root
        _bind_data_root(data_root)
    sink = ProgressSink(progress_path or None, on_progress)
    if mode == "full":
        sink.update(step="start", hint="正在准备全量合并")
    elif mode == "after_cursor":
        sink.update(step="start", hint="正在准备合并停点后的新消息")
    else:
        sink.update(step="start", hint="正在准备读取聊天")
    try:
        if mode == "search":
            qn = str(q or "").strip()
            if not qn:
                raise ValueError("请输入关键词")
            sink.update(step="pull", hint="正在搜索本群聊天")
            try:
                lim_in = int(limit or 0)
            except (TypeError, ValueError):
                lim_in = 50
            rows = L.search_session(
                qn, cid, source_id=str(source_id or ""), limit=lim_in,
            )
            items = [_normalize_msg(dict(x)) for x in rows if isinstance(x, dict)]
            sink.update(step="done", pulled=len(items), hint="搜索完成，%d 条" % len(items))
            return {
                "items": items,
                "count": len(items),
                "q": qn,
                "readMode": "local",
            }

        if mode == "filename":
            sink.update(step="pull", hint="正在查找附件名")
            name = L.lookup_message_filename(
                cid, message_id, source_id=str(source_id or ""),
            )
            sink.update(step="done", hint="查找完成")
            return {"filename": str(name or ""), "readMode": "local"}

        sink.update(step="sources", hint="正在列出各电脑")
        srcs = list(L.list_sources() or [])
        want = str(source_id or "").strip()
        if want and want not in ("*", "all"):
            srcs = [s for s in srcs if str(s.get("id") or "") == want]
        total = len(srcs)
        sink.update(step="sources", replicaDone=0, replicaTotal=total, hint="共 %d 台电脑" % total)

        around_id = str(around_id or "").strip()
        around_time = str(around_time or "").strip()
        want_around = bool(around_id or around_time)
        off = max(0, int(offset or 0))
        fe = max(0, int(from_end or 0))
        window = bool(tail or fe)
        cap = 2000 if (mode == "full" or window or want_around or mode == "after_cursor") else 200
        lim = max(1, min(int(limit or 80), cap))
        cursor = str(after_cursor or "").strip()
        if mode == "full" or mode == "after_cursor" or want_around:
            per_src = 0
        elif window:
            per_src = fe + lim
        else:
            per_src = min(2000, max(off + lim, lim))
        start_date = str(start_date or "")[:10]
        end_date = str(end_date or "")[:10]

        nonempty = []
        replicas = []
        display = ""
        pulled = 0
        truncated_any = False
        for i, src in enumerate(srcs):
            if not isinstance(src, dict):
                continue
            sid = str(src.get("id") or "")
            label = source_label(src)
            sink.update(
                step="pull",
                replicaDone=i,
                replicaTotal=total,
                replicaLabel=label,
                pulled=pulled,
                hint="正在读取「%s」的聊天（%d/%d）" % (label or sid, i + 1, total or 1),
            )
            msgs, trunc = [], False
            try:
                if L.has_source(sid):
                    if mode == "after_cursor" and cursor:
                        msgs, trunc = L.read_after_cursor(
                            sid, cid, cursor, start_date=start_date, end_date=end_date,
                        )
                    else:
                        msgs, trunc = L.read_window(
                            sid, cid,
                            need=0 if (mode == "full" or want_around) else per_src,
                            start_date=start_date, end_date=end_date,
                        )
            except Exception:
                msgs, trunc = [], False
            truncated_any = truncated_any or bool(trunc)
            n = len(msgs or [])
            pulled += n
            replicas.append({
                "source_id": sid,
                "kind": str(src.get("kind") or ""),
                "label": label,
                "msg_count": n,
            })
            if n:
                nonempty.append((msgs, src))
                for m in msgs:
                    if not isinstance(m, dict):
                        continue
                    name = str(m.get("session_name") or m.get("display_name") or "").strip()
                    if name:
                        display = better_session_name(display, name)
            sink.update(
                step="pull",
                replicaDone=i + 1,
                replicaTotal=total,
                replicaLabel=label,
                pulled=pulled,
                hint="已读完「%s」，累计 %d 条（%d/%d）" % (label or sid, pulled, i + 1, total or 1),
            )
        fused_total = sum(len(msgs or []) for msgs, _src in nonempty)
        sink.update(
            step="fuse",
            replicaDone=total,
            replicaTotal=total,
            pulled=pulled,
            fused=0,
            fusedTotal=fused_total,
            hint="正在去重合并 %d 条" % fused_total,
        )

        def _fuse_progress(info):
            p = info if isinstance(info, dict) else {}
            sink.update(
                step="fuse",
                fused=_i(p.get("fused")),
                fusedTotal=_i(p.get("fusedTotal")) or fused_total,
                pulled=pulled,
                replicaDone=total,
                replicaTotal=total,
                hint="正在去重合并 %d / %d 条" % (_i(p.get("fused")), _i(p.get("fusedTotal")) or fused_total),
            )

        merged = merge_messages(nonempty, cid, on_progress=_fuse_progress)
        have = [r for r in replicas if int(r.get("msg_count") or 0) > 0]
        if mode in ("full", "after_cursor"):
            around_idx = find_message_index(merged, around_id, around_time) if want_around else -1
            result = {
                "items": merged,
                "count": len(merged),
                "total": len(merged),
                "offset": 0,
                "limit": len(merged),
                "session_id": cid,
                "replicas": have or replicas,
                "display_name": display,
                "readMode": "local",
                "hasEarlier": False,
                "hasNewer": False,
                "fromEnd": 0,
                "aroundHit": around_idx >= 0,
                "aroundIndex": around_idx if around_idx >= 0 else 0,
            }
        else:
            result = page_from_merged(
                merged,
                offset=off,
                limit=lim,
                tail=tail,
                from_end=fe,
                around_id=around_id,
                around_time=around_time,
                truncated_any=truncated_any,
                replicas=have or replicas,
                display_name=display,
                session_id=cid,
            )
        sink.update(
            step="done",
            fused=len(result.get("items") or []),
            fusedTotal=fused_total,
            pulled=pulled,
            replicaDone=total,
            replicaTotal=total,
            hint="合并完成，%d 条" % len(result.get("items") or []),
        )
        return result
    finally:
        sink.close()
        if orig_root is not None:
            L.data_root = orig_root  # type: ignore[method-assign]


def _project_root() -> Path:
    return _ROOT


async def run_exclusive_full_merge_async(
    session_id: str,
    *,
    source_id: str = "",
    start_date: str = "",
    end_date: str = "",
    on_progress=None,
    data_root: str = "",
) -> dict:
    """拉起全量合并子进程。"""
    return await run_local_merge_async(
        session_id,
        mode="full",
        source_id=source_id,
        start_date=start_date,
        end_date=end_date,
        on_progress=on_progress,
        data_root=data_root,
    )


async def run_local_merge_async(
    session_id: str,
    *,
    mode: str = "full",
    source_id: str = "",
    start_date: str = "",
    end_date: str = "",
    after_cursor: str = "",
    q: str = "",
    message_id: int = 0,
    offset: int = 0,
    limit: int = 80,
    tail: bool = False,
    from_end: int = 0,
    around_id: str = "",
    around_time: str = "",
    on_progress=None,
    data_root: str = "",
) -> dict:
    """拉起本地合并子进程，轮询心跳文件，结束后读结果。"""
    from .wecom_client import WecomError

    cid = str(session_id or "").strip()
    if not cid:
        raise WecomError("BAD_REQUEST", "缺少 session_id")
    work = Path(tempfile.mkdtemp(prefix="wecom_fm_"))
    progress_path = work / "progress.json"
    result_path = work / "result.pkl"
    error_path = work / "error.txt"
    cmd = [
        sys.executable, "-m", "app.wecom_full_merge",
        "--session-id", cid,
        "--mode", str(mode or "full"),
        "--source-id", str(source_id or ""),
        "--start-date", str(start_date or "")[:10],
        "--end-date", str(end_date or "")[:10],
        "--after-cursor", str(after_cursor or ""),
        "--q", str(q or ""),
        "--message-id", str(int(message_id or 0)),
        "--offset", str(int(offset or 0)),
        "--limit", str(int(limit or 80)),
        "--from-end", str(int(from_end or 0)),
        "--around-id", str(around_id or ""),
        "--around-time", str(around_time or ""),
        "--progress", str(progress_path),
        "--result", str(result_path),
        "--error", str(error_path),
    ]
    if tail:
        cmd.append("--tail")
    if data_root:
        cmd += ["--data-root", str(data_root)]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(_ROOT) + os.pathsep + str(env.get("PYTHONPATH") or "")
    env["PYTHONUTF8"] = "1"
    kwargs = {
        "cwd": str(_ROOT),
        "env": env,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "stdin": asyncio.subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    proc = await asyncio.create_subprocess_exec(*cmd, **kwargs)
    last = {}
    try:
        while True:
            try:
                await asyncio.wait_for(proc.wait(), timeout=0.4)
                break
            except asyncio.TimeoutError:
                cur = read_progress_file(progress_path)
                if cur and cur != last:
                    last = cur
                    if on_progress:
                        try:
                            on_progress(cur)
                        except Exception:
                            pass
        stdout, stderr = b"", b""
        try:
            stdout, stderr = await proc.communicate()
        except Exception:
            pass
        if last and on_progress:
            try:
                on_progress(last)
            except Exception:
                pass
        err_txt = ""
        if error_path.is_file():
            try:
                err_txt = error_path.read_text(encoding="utf-8", errors="replace")[:400]
            except Exception:
                err_txt = ""
        if proc.returncode != 0:
            detail = err_txt or (stderr or stdout or b"").decode("utf-8", "replace")[:400]
            raise WecomError("MERGE", detail or ("合并子进程失败 %s" % proc.returncode))
        if not result_path.is_file():
            raise WecomError("MERGE", err_txt or "合并没有写出结果")
        with result_path.open("rb") as f:
            data = pickle.load(f)
        if not isinstance(data, dict):
            raise WecomError("MERGE", "合并结果格式不对")
        if on_progress:
            try:
                on_progress({
                    "step": "done",
                    "hint": "合并完成，%d 条" % len(data.get("items") or []),
                    "fused": len(data.get("items") or []),
                    "elapsedSec": _i((last or {}).get("elapsedSec")),
                    "replicaDone": _i((last or {}).get("replicaDone")),
                    "replicaTotal": _i((last or {}).get("replicaTotal")),
                    "pulled": _i((last or {}).get("pulled")),
                    "fusedTotal": _i((last or {}).get("fusedTotal")),
                })
            except Exception:
                pass
        return data
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                await proc.wait()
            except Exception:
                pass
        shutil.rmtree(work, ignore_errors=True)


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wecom_full_merge")
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--mode", default="full")
    parser.add_argument("--source-id", default="")
    parser.add_argument("--start-date", default="")
    parser.add_argument("--end-date", default="")
    parser.add_argument("--after-cursor", default="")
    parser.add_argument("--q", default="")
    parser.add_argument("--message-id", type=int, default=0)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--limit", type=int, default=80)
    parser.add_argument("--from-end", type=int, default=0)
    parser.add_argument("--around-id", default="")
    parser.add_argument("--around-time", default="")
    parser.add_argument("--tail", action="store_true")
    parser.add_argument("--progress", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--error", default="")
    parser.add_argument("--data-root", default="")
    args = parser.parse_args(argv)
    err_path = Path(args.error) if args.error else Path(args.result).with_suffix(".err.txt")
    try:
        data = merge_local_sync(
            args.session_id,
            mode=args.mode,
            source_id=args.source_id,
            start_date=args.start_date,
            end_date=args.end_date,
            after_cursor=args.after_cursor,
            q=args.q,
            message_id=args.message_id,
            offset=args.offset,
            limit=args.limit,
            tail=bool(args.tail),
            from_end=args.from_end,
            around_id=args.around_id,
            around_time=args.around_time,
            progress_path=args.progress,
            data_root=args.data_root,
        )
        tmp = Path(args.result).with_suffix(".pkl.tmp")
        with tmp.open("wb") as f:
            pickle.dump(data, f, protocol=4)
        os.replace(tmp, args.result)
        return 0
    except Exception as e:
        try:
            err_path.write_text("%s: %s" % (type(e).__name__, e), encoding="utf-8")
        except Exception:
            pass
        return 2


if __name__ == "__main__":
    raise SystemExit(_cli())
