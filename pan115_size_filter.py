# -*- coding: utf-8 -*-
"""
TgtoDrive 插件：115 大文件预过滤

用途：在 TgtoDrive 影视整理（刮削/洗版）之前，拦下单个视频文件
超过阈值（默认 50 GiB）的文件，避免它把媒体库里原来的小文件洗版掉。

两种模式：
1. source_filter（整理源过滤，默认）
   递归扫描整理源目录，只处理超限视频：移到隔离目录或删除（进回收站）。
   其余文件原地不动，照常被 TgtoDrive 整理。
   注意：这是“抢在整理前清理”，请把插件定时设得比整理扫描更频繁；
   仍有极小概率新文件刚落地就被整理扫到。想零竞态用模式 2。

2. inbox_gate（收件箱闸门，推荐零竞态）
   转存先落到一个不参与整理的收件箱目录，插件逐个检查收件箱的
   顶层条目：文件夹内只要有超限视频，整个文件夹隔离/删除；
   没有超限的，整个文件夹原样移到整理源目录（保留字幕与结构）。
   散文件同理。整理源只会收到已通过过滤的内容。

安全默认值：dry_run 默认开启，只报告不移动/删除。
先用测试目录跑通、核对日志，再关闭 dry_run 并设定时。

本插件直接调用 115 网页接口（webapi.115.com）。默认继承模式下，插件
凭 TgtoDrive 的 OpenAPI 令牌调用 POST /api/115/openapi-cookie，临时
取得宿主当前保存的 115 Cookie，只在本轮内存中使用，不落盘、不进日志；
你只需在「实用工具 → OpenAPI」创建一个令牌填进插件表单。也可切换为
手动模式，直接填 115 Cookie。
注意 TgtoDrive 插件表单的 password 字段只是界面遮蔽，保存值是服务器
上的明文 JSON，请确保 TgtoDrive 本身不暴露公网、db 目录不外泄。
OpenAPI 令牌具有后台管理员权限，只给可信插件使用，可随时撤销。
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request

PLUGIN_MANIFEST = {
    "schema_version": 1,
    "id": "pan115-size-filter",
    "name": "115 大文件预过滤（防洗版）",
    "version": "1.1.0",
    "description": "整理前拦下超过阈值的单个视频文件，隔离或删除，避免洗版掉原有小文件",
    "author": "Muse",
    "timeout": 1800,
    "inputs": [
        {
            "name": "auth_mode",
            "label": "115 凭据来源",
            "type": "select",
            "default": "inherit",
            "options": [
                {"label": "继承 TgtoDrive 已登录的 115 Cookie（推荐）", "value": "inherit"},
                {"label": "手动填写 115 Cookie", "value": "manual"},
            ],
            "help": "继承模式需在「实用工具 → OpenAPI」创建访问令牌填到下面，插件临时取宿主 Cookie，只在内存中使用。",
        },
        {
            "name": "openapi_token",
            "label": "TgtoDrive OpenAPI 令牌（继承模式必填）",
            "type": "password",
            "default": "",
            "help": "在「实用工具 → OpenAPI」创建。令牌有后台管理员权限，只填在自己的 TgtoDrive 里，可随时撤销。",
        },
        {
            "name": "openapi_base_url",
            "label": "TgtoDrive 地址（继承模式）",
            "type": "text",
            "default": "http://127.0.0.1:12366",
            "help": "插件在容器内运行时默认即可；端口改过或反代部署时按实际填写。",
        },
        {
            "name": "cookie",
            "label": "115 Cookie（手动模式必填）",
            "type": "password",
            "default": "",
            "help": "仅手动模式使用：登录 115.com 后浏览器里的 Cookie，需含 UID/CID/SEID。不要发给任何人。",
        },
        {
            "name": "mode",
            "label": "过滤模式",
            "type": "select",
            "default": "source_filter",
            "options": [
                {"label": "整理源过滤：只拦超限文件，其余原地不动", "value": "source_filter"},
                {"label": "收件箱闸门：通过的才放行到整理源（零竞态）", "value": "inbox_gate"},
            ],
            "help": "闸门模式需要另外准备一个不参与整理的收件箱目录作为扫描目录。",
        },
        {
            "name": "scan_cid",
            "label": "扫描目录 ID（cid）",
            "type": "text",
            "required": True,
            "help": "整理源目录 ID；闸门模式填收件箱目录 ID。不能填根目录 0。",
        },
        {
            "name": "pass_cid",
            "label": "放行目录 ID（整理源，闸门模式必填）",
            "type": "text",
            "default": "",
            "help": "仅闸门模式使用：通过过滤的条目移到这里，再由 TgtoDrive 整理。",
        },
        {
            "name": "quarantine_cid",
            "label": "隔离目录 ID（隔离模式必填）",
            "type": "text",
            "default": "",
            "help": "超限文件移到这里。隔离目录不要放在扫描/整理范围内。",
        },
        {
            "name": "over_action",
            "label": "超限文件处理",
            "type": "select",
            "default": "quarantine",
            "options": [
                {"label": "移到隔离目录（推荐，先核对再删）", "value": "quarantine"},
                {"label": "直接删除（进 115 回收站）", "value": "delete"},
            ],
        },
        {
            "name": "threshold_gib",
            "label": "单文件上限（GiB）",
            "type": "number",
            "default": 50,
            "min": 0.1,
            "max": 10000,
            "step": 0.1,
            "help": "单个视频文件严格大于该值才拦截；正好等于不拦截。50 GiB = 53687091200 字节。",
        },
        {
            "name": "dry_run",
            "label": "演练模式（只报告，不移动/删除）",
            "type": "boolean",
            "default": True,
            "help": "首次务必开启，核对日志无误后再关闭。",
        },
        {
            "name": "video_exts",
            "label": "视频扩展名（逗号分隔）",
            "type": "text",
            "default": "mkv,mp4,iso,ts,m2ts,avi,mov,wmv,flv,webm,mpg,mpeg,rmvb",
        },
        {
            "name": "max_actions",
            "label": "单次最多处理条目数",
            "type": "number",
            "default": 100,
            "min": 1,
            "max": 1000,
            "step": 1,
            "help": "安全上限，防止目录填错时一次动太多文件。",
        },
        {
            "name": "interval_seconds",
            "label": "请求间隔（秒）",
            "type": "number",
            "default": 0.5,
            "min": 0,
            "max": 10,
            "step": 0.1,
        },
        {
            "name": "proxy",
            "label": "代理（可选）",
            "type": "text",
            "default": "",
            "help": "留空为直连 115。需要代理时填 http://host:port。",
        },
    ],
}

API_BASE = "https://webapi.115.com"
MAX_SCAN_ITEMS = 20000
MAX_DEPTH = 20


def _item_id(item):
    return str(item.get("fid") or item.get("cid") or "")


def _is_folder(item):
    return not item.get("fid")


def _item_name(item):
    return str(item.get("n") or item.get("name") or item.get("file_name") or "")


def _item_size(item):
    for key in ("s", "size", "file_size"):
        value = item.get(key)
        if value is not None:
            try:
                return int(value)
            except (TypeError, ValueError):
                return 0
    return 0


def _parse_exts(text):
    exts = set()
    for part in str(text or "").replace("，", ",").split(","):
        ext = part.strip().lower().lstrip(".")
        if ext:
            exts.add(ext)
    return exts


def _is_video(name, exts):
    if "." not in name:
        return False
    return name.rsplit(".", 1)[-1].lower() in exts


def _gib(size):
    return round(size / float(1024 ** 3), 2)


class Pan115(object):
    def __init__(self, cookie, interval=0.5, proxy=""):
        self.cookie = cookie.strip()
        self.interval = max(0.0, float(interval or 0))
        self._last_request = 0.0
        if proxy:
            handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        else:
            handler = urllib.request.ProxyHandler({})
        self.opener = urllib.request.build_opener(handler)

    def _request(self, method, path, params=None, form=None):
        if self.interval:
            wait = self.interval - (time.time() - self._last_request)
            if wait > 0:
                time.sleep(wait)
        url = API_BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None
        headers = {
            "Cookie": self.cookie,
            "Referer": "https://115.com/",
            "Origin": "https://115.com",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
        }
        if form is not None:
            data = urllib.parse.urlencode(form).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=30) as response:
                body = response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace") if exc.fp else ""
            raise RuntimeError("115 接口 HTTP %s：%s" % (exc.code, body[:200]))
        except urllib.error.URLError as exc:
            raise RuntimeError("115 接口连接失败：%s" % exc.reason)
        finally:
            self._last_request = time.time()
        try:
            payload = json.loads(body)
        except ValueError:
            raise RuntimeError("115 接口返回非 JSON（Cookie 可能已失效）：%s" % body[:200])
        if isinstance(payload, dict):
            state = payload.get("state")
            errno = payload.get("errno")
            if state is False or (errno not in (None, 0, "0") and state is not True):
                message = (
                    payload.get("error")
                    or payload.get("msg")
                    or payload.get("message")
                    or ("errno=%s" % errno)
                )
                raise RuntimeError("115 接口报错：%s" % message)
        return payload

    def list_dir(self, cid):
        items = []
        offset = 0
        limit = 1000
        while True:
            payload = self._request(
                "GET",
                "/files",
                params={
                    "aid": 1,
                    "cid": cid,
                    "o": "user_ptime",
                    "asc": 0,
                    "offset": offset,
                    "show_dir": 1,
                    "limit": limit,
                    "snap": 0,
                    "natsort": 1,
                    "format": "json",
                },
            )
            batch = payload.get("data") or payload.get("list") or []
            if not isinstance(batch, list):
                batch = []
            items.extend(batch)
            offset += len(batch)
            total = payload.get("count") or payload.get("total") or 0
            try:
                total = int(total)
            except (TypeError, ValueError):
                total = 0
            if not batch or len(batch) < limit or (total and offset >= total):
                break
            if len(items) >= MAX_SCAN_ITEMS:
                break
        return items

    def move(self, item_id, target_cid):
        return self._request(
            "POST", "/files/move", form={"pid": target_cid, "fid": item_id}
        )

    def delete(self, item_id, parent_cid=""):
        form = {"fid[0]": item_id, "ignore_warn": "1"}
        if parent_cid:
            form["pid"] = parent_cid
        return self._request("POST", "/rb/delete", form=form)


def _collect_files(client, root_cid, skip_ids):
    """递归收集 root_cid 下全部文件，返回 (files, truncated)。"""
    files = []
    truncated = False
    stack = [(str(root_cid), 0)]
    visited = set()
    while stack:
        cid, depth = stack.pop()
        if cid in visited or cid in skip_ids or depth > MAX_DEPTH:
            continue
        visited.add(cid)
        for item in client.list_dir(cid):
            if _is_folder(item):
                folder_id = _item_id(item)
                if folder_id and folder_id not in skip_ids:
                    stack.append((folder_id, depth + 1))
            else:
                entry = dict(item)
                entry["_parent_cid"] = cid
                files.append(entry)
                if len(files) >= MAX_SCAN_ITEMS:
                    truncated = True
                    return files, truncated
    return files, truncated


def _validate(params):
    auth_mode = params.get("auth_mode") or "inherit"
    if auth_mode not in ("inherit", "manual"):
        raise ValueError("未知凭据来源：%s" % auth_mode)
    cookie = str(params.get("cookie") or "").strip()
    openapi_token = str(params.get("openapi_token") or "").strip()
    openapi_base_url = str(
        params.get("openapi_base_url") or "http://127.0.0.1:12366"
    ).strip().rstrip("/")
    if auth_mode == "manual":
        if not cookie:
            raise ValueError("手动模式请填写 115 Cookie，或切换为继承模式")
        for key in ("UID=", "CID=", "SEID="):
            if key not in cookie:
                raise ValueError("Cookie 缺少 %s，请重新从浏览器复制完整 Cookie" % key)
    else:
        if not openapi_token:
            raise ValueError(
                "继承模式请填写 TgtoDrive OpenAPI 令牌"
                "（实用工具 → OpenAPI 创建），或切换为手动模式"
            )
        if not openapi_base_url.startswith(("http://", "https://")):
            raise ValueError("TgtoDrive 地址必须以 http:// 或 https:// 开头")
    mode = params.get("mode") or "source_filter"
    if mode not in ("source_filter", "inbox_gate"):
        raise ValueError("未知模式：%s" % mode)
    over_action = params.get("over_action") or "quarantine"
    if over_action not in ("quarantine", "delete"):
        raise ValueError("未知处理方式：%s" % over_action)

    def _cid(name, required):
        value = str(params.get(name) or "").strip()
        if not value:
            if required:
                raise ValueError("请填写 %s" % name)
            return ""
        if not value.isdigit():
            raise ValueError("%s 必须是数字目录 ID，当前值：%s" % (name, value))
        return value

    scan_cid = _cid("scan_cid", True)
    if scan_cid == "0":
        raise ValueError("扫描目录不能是根目录 0，请填具体的待整理/收件箱目录 ID")
    pass_cid = _cid("pass_cid", mode == "inbox_gate")
    quarantine_cid = _cid("quarantine_cid", over_action == "quarantine")
    ids = [value for value in (scan_cid, pass_cid, quarantine_cid) if value]
    if len(ids) != len(set(ids)):
        raise ValueError("扫描、放行、隔离目录不能是同一个目录")
    threshold_gib = float(params.get("threshold_gib") or 50)
    if threshold_gib <= 0:
        raise ValueError("单文件上限必须大于 0")
    return {
        "auth_mode": auth_mode,
        "cookie": cookie,
        "openapi_token": openapi_token,
        "openapi_base_url": openapi_base_url,
        "mode": mode,
        "over_action": over_action,
        "scan_cid": scan_cid,
        "pass_cid": pass_cid,
        "quarantine_cid": quarantine_cid,
        "threshold_bytes": int(threshold_gib * (1024 ** 3)),
        "threshold_gib": threshold_gib,
        "dry_run": bool(params.get("dry_run", True)),
        "exts": _parse_exts(params.get("video_exts")),
        "max_actions": max(1, int(params.get("max_actions") or 100)),
        "interval": float(params.get("interval_seconds") or 0),
        "proxy": str(params.get("proxy") or "").strip(),
    }


def execute(params, client):
    cfg = _validate(params)
    if not cfg["exts"]:
        raise ValueError("视频扩展名不能为空")
    skip_ids = {value for value in (cfg["pass_cid"], cfg["quarantine_cid"]) if value}
    dry = cfg["dry_run"]
    prefix = "[演练] " if dry else ""
    actions = []
    errors = []

    def record(name, size, action, status):
        actions.append(
            {"name": name, "size_gib": _gib(size), "action": action, "status": status}
        )
        print("%s%s：%s（%.2f GiB）%s" % (prefix, action, name, _gib(size), status))

    def handle_over(item_id, name, size, parent_cid):
        if cfg["over_action"] == "delete":
            action = "删除超限文件"
            if not dry:
                client.delete(item_id, parent_cid)
        else:
            action = "隔离超限文件"
            if not dry:
                client.move(item_id, cfg["quarantine_cid"])
        record(name, size, action, "待执行" if dry else "已完成")

    if cfg["mode"] == "source_filter":
        files, truncated = _collect_files(client, cfg["scan_cid"], skip_ids)
        over = [
            item
            for item in files
            if _is_video(_item_name(item), cfg["exts"])
            and _item_size(item) > cfg["threshold_bytes"]
        ]
        over.sort(key=_item_size, reverse=True)
        print(
            "扫描完成：共 %d 个文件，超限视频 %d 个（上限 %.2f GiB）%s"
            % (len(files), len(over), cfg["threshold_gib"], "，已达扫描上限截断" if truncated else "")
        )
        for item in over[: cfg["max_actions"]]:
            try:
                handle_over(
                    _item_id(item),
                    _item_name(item),
                    _item_size(item),
                    item.get("_parent_cid", ""),
                )
            except Exception as exc:  # 单个失败不中断整轮
                errors.append({"name": _item_name(item), "error": str(exc)})
                print("处理失败：%s：%s" % (_item_name(item), exc))
        summary = {
            "mode": cfg["mode"],
            "dry_run": dry,
            "scanned_files": len(files),
            "over_limit": len(over),
            "handled": len(actions),
            "skipped_by_cap": max(0, len(over) - cfg["max_actions"]),
            "truncated": truncated,
        }
    else:
        top_items = client.list_dir(cfg["scan_cid"])
        passed = 0
        blocked = 0
        handled = 0
        for item in top_items:
            item_id = _item_id(item)
            name = _item_name(item)
            if not item_id or item_id in skip_ids:
                continue
            if handled >= cfg["max_actions"]:
                print("已达单次处理上限 %d，其余留到下一轮" % cfg["max_actions"])
                break
            try:
                if _is_folder(item):
                    files, _truncated = _collect_files(client, item_id, skip_ids)
                    over = [
                        entry
                        for entry in files
                        if _is_video(_item_name(entry), cfg["exts"])
                        and _item_size(entry) > cfg["threshold_bytes"]
                    ]
                    if over:
                        biggest = max(over, key=_item_size)
                        blocked += 1
                        handle_over(
                            item_id,
                            "%s（内含 %s）" % (name, _item_name(biggest)),
                            _item_size(biggest),
                            cfg["scan_cid"],
                        )
                    else:
                        passed += 1
                        if not dry:
                            client.move(item_id, cfg["pass_cid"])
                        record(name, sum(_item_size(entry) for entry in files),
                               "放行到整理源", "待执行" if dry else "已完成")
                else:
                    size = _item_size(item)
                    if _is_video(name, cfg["exts"]) and size > cfg["threshold_bytes"]:
                        blocked += 1
                        handle_over(item_id, name, size, cfg["scan_cid"])
                    else:
                        passed += 1
                        if not dry:
                            client.move(item_id, cfg["pass_cid"])
                        record(name, size, "放行到整理源", "待执行" if dry else "已完成")
                handled += 1
            except Exception as exc:
                errors.append({"name": name, "error": str(exc)})
                print("处理失败：%s：%s" % (name, exc))
        summary = {
            "mode": cfg["mode"],
            "dry_run": dry,
            "top_level_items": len(top_items),
            "passed": passed,
            "blocked": blocked,
            "handled": handled,
        }

    summary["actions"] = actions[:100]
    summary["errors"] = errors[:100]
    if dry:
        print("演练模式：以上均未真正移动/删除，确认无误后关闭演练模式再运行。")
    return summary


def fetch_inherited_cookie(base_url, token, opener=None):
    """凭 TgtoDrive OpenAPI 令牌临时取得宿主保存的 115 Cookie。

    只返回给调用方在本轮内存中使用；不打印、不落盘。
    """
    url = base_url.rstrip("/") + "/api/115/openapi-cookie"
    request = urllib.request.Request(
        url,
        data=b"{}",
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    if opener is None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=15) as response:
            body = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        hints = {
            401: "OpenAPI 令牌无效或已撤销，请在「实用工具 → OpenAPI」重新创建",
            403: "OpenAPI 令牌无权读取 115 Cookie",
            503: "TgtoDrive 当前没有可用的 115 Cookie，请先在宿主里登录 115",
        }
        raise RuntimeError(
            "继承 115 Cookie 失败（HTTP %s）：%s"
            % (exc.code, hints.get(exc.code, "请检查 TgtoDrive 地址与令牌"))
        )
    except urllib.error.URLError as exc:
        raise RuntimeError(
            "连不上 TgtoDrive（%s），请检查插件表单里的 TgtoDrive 地址" % exc.reason
        )
    try:
        payload = json.loads(body)
    except ValueError:
        raise RuntimeError("继承 115 Cookie 失败：TgtoDrive 返回非 JSON")
    cookie = str(payload.get("cookie") or "").strip()
    if not payload.get("success") or not cookie:
        raise RuntimeError("继承 115 Cookie 失败：宿主未返回 Cookie，请先在 TgtoDrive 里登录 115")
    return cookie


def run(params, context):
    cfg = _validate(params)
    if cfg["auth_mode"] == "inherit":
        cookie = fetch_inherited_cookie(cfg["openapi_base_url"], cfg["openapi_token"])
        print("已继承 TgtoDrive 当前的 115 登录态（Cookie 仅在本轮内存中使用）")
    else:
        cookie = cfg["cookie"]
    client = Pan115(cookie, interval=cfg["interval"], proxy=cfg["proxy"])
    return execute(params, client)
