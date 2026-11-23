"""零网络的验收画报：仅使用本次运行快照、留底和关页前留证。"""
import base64
from collections import Counter
import hashlib
from html import escape
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from toolbox.gui.data_layout import checked_path
from toolbox.models import MODULE_LABELS, MODULE_ORDER
from toolbox.report.artifacts import atomic_text, run_directory
from toolbox.report.baseline import _baseline_data
from toolbox.report.excel import report_data


def text(value):
    return escape(str(_baseline_data(value) if value is not None else ""), quote=True)


def json_script(value):
    return json.dumps(_baseline_data(value), ensure_ascii=False).replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


def image_url(value):
    """只接受 HTTPS 图像；本地证据须另外通过文件边界校验。"""
    if not isinstance(value, str) or re.search(r"[\x00-\x20\\]", value):
        return ""
    if value.startswith("//"):
        value = "https:" + value
    try:
        parts = urlsplit(value)
        if parts.scheme.lower() != "https" or not parts.hostname or parts.username or parts.password:
            return ""
        if parts.port not in (None, 443):
            return ""
    except ValueError:
        return ""
    return _baseline_data(value)


def local_image(run_dir, value):
    if not isinstance(value, (str, Path)):
        return ""
    path = Path(value)
    if not path.is_absolute():
        path = Path(run_dir) / path
    try:
        path = checked_path(run_dir, path)
        relative = path.relative_to(Path(run_dir).absolute())
        if (len(relative.parts) != 3 or relative.parts[0] not in ("proofs", "shots")
                or not relative.parts[1].isdigit() or not re.fullmatch(r"[A-Za-z0-9_-]+\.png", relative.name)
                or not path.is_file()):
            return ""
        return relative.as_posix()
    except (OSError, ValueError):
        return ""


def _read_json(run_dir, path):
    checked_path(run_dir, path)
    if not path.is_file():
        return {}
    if path.stat().st_size > 10 * 1024 * 1024:
        raise ValueError("验收摘要过大")
    value = json.loads(path.read_text(encoding="utf-8"))
    return _baseline_data(value) if isinstance(value, dict) else {}


def build_visual_data(store, run_id, run_dir):
    run_dir = Path(run_dir).absolute()
    checked_path(run_dir.parent, run_dir, directory=True)
    data = report_data(store, run_id)
    cards = []
    for item in data["items"]:
        item_id = item["item_id"]
        if not re.fullmatch(r"[0-9]+", item_id):
            raise ValueError("运行商品编号不合法")
        before, errors = {}, []
        for row in data["details"]:
            if row["item_id"] != item_id:
                continue
            module = row["module"]
            # 仅本次目录内的留底，不能把上次完成证据冒充本次的新状态。
            attempt = row.get("attempt", 1)
            if type(attempt) is int and attempt > 0:
                path = run_dir / "baselines" / item_id / ("{}-{}.json".format(module, attempt))
                try:
                    before[module] = _read_json(run_dir, path).get("data", {})
                except (ValueError, OSError):
                    errors.append("更换前留底不可读取")
        try:
            after = _read_json(run_dir, run_dir / "proofs" / item_id / "after.json")
        except (ValueError, OSError):
            after = {}
            errors.append("验收摘要不可读取")
        expected_stage = "dry_verify" if item["status"] == "dry" else "readback"
        if (item["status"] not in ("dry", "done") or after.get("item_id") != item_id
                or after.get("stage") != expected_stage):
            after = {}
        proofs = []
        directory = run_dir / "proofs" / item_id
        try:
            checked_path(run_dir, directory, directory=True)
            if after:
                proofs = [local_image(run_dir, path) for path in sorted(directory.glob("*.png"))
                          if path.name != "source.png"]
        except (OSError, ValueError):
            errors.append("验收截图不可读取")
        failures = [row for row in data["failures"] if row["item_id"] == item_id]
        shots = [local_image(run_dir, row.get("screenshot_path", "")) for row in failures]
        title = item.get("title") or next((v.get("title") for v in before.values() if v.get("title")), "")
        cards.append({"item_id": item_id, "status": item["status"], "title": title,
                      "note": item.get("note", ""), "reason": item.get("reason", ""),
                      "before": before, "after": after.get("modules", {}),
                      "source": local_image(run_dir, directory / "source.png") if after else "",
                      "proofs": list(filter(None, proofs)), "shots": list(filter(None, shots)),
                      "failures": failures, "warnings": errors + after.get("warnings", []),
                      "stage": after.get("stage", "")})
    return {"run": _baseline_data(data["run"]), "cards": cards,
            "counts": dict(Counter(card["status"] for card in cards))}


STYLE = """
:root{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','Microsoft YaHei',sans-serif;color:#23313d;background:#f0f3f5}
*{box-sizing:border-box}body{margin:0}header{background:#12394a;color:#fff;padding:36px max(4vw,20px)}h1{margin:8px 0;font-size:30px}
.eyebrow{letter-spacing:.16em;color:#9cd8d6;font-size:12px}header p{color:#d1e4e9}.badge{display:inline-block;padding:7px 12px;border-radius:6px;font-size:14px;font-weight:700;background:#dce8ed;color:#234754}
.done{background:#dcf6e8;color:#145c39}.dry{background:#fff0c5;color:#7e4700}.failed,.attention,.invalid{background:#ffe2df;color:#9b211c}
nav{position:sticky;top:0;z-index:2;background:#fffffff5;border-bottom:1px solid #d3dce1;padding:14px 4vw;display:flex;gap:8px;flex-wrap:wrap}
button,input{font:inherit;padding:9px 13px;border:1px solid #b7c9d2;border-radius:6px;background:white}button{cursor:pointer}button[aria-pressed=true]{background:#174d60;color:white}input{flex:1;min-width:220px}
main{max-width:1500px;margin:auto;padding:24px 4vw}article{background:white;border:1px solid #d8e1e7;border-radius:12px;margin:0 0 28px;overflow:hidden;scroll-margin-top:100px}
article.active{outline:3px solid #168780}article>h2{font-size:19px;margin:0;padding:20px 24px;border-bottom:1px solid #e6ecef;display:flex;align-items:center;justify-content:space-between;gap:12px}
.columns{display:grid;grid-template-columns:minmax(220px,28%) 1fr}.anchor{background:#f7f9fa;padding:24px;border-right:1px solid #e5ebef}.updated{padding:24px;min-width:0}h3{font-size:15px;margin:0 0 14px}h4{font-size:14px;margin:22px 0 10px}
.gallery,.sku{display:flex;gap:12px;overflow:auto;padding:4px 0 12px}.tile{margin:0;position:relative;flex:0 0 122px}.tile img{display:block;width:122px;height:155px;object-fit:contain;background:#edf1f3;border-radius:6px;cursor:zoom-in}
.tile figcaption{font-size:12px;margin-top:6px;overflow-wrap:anywhere}.order{position:absolute;top:5px;left:5px;padding:3px 6px;background:#124b60;color:white;border-radius:4px;font-weight:700;font-size:12px}.anchor .tile{width:100%}.anchor .tile img{width:100%;height:200px}
.muted{color:#6c7d89;font-size:13px}.error{background:#fff0ec;color:#9c3125;padding:12px;border-radius:6px;overflow-wrap:anywhere}.proofs img{width:210px;height:130px}.proofs .tile{flex-basis:210px}article:target{outline:3px solid #168780}table{border-collapse:collapse;font-size:13px;display:block;overflow:auto}td,th{border:1px solid #dce5ea;padding:9px 14px;white-space:nowrap}th{background:#edf4f6}
dialog{border:0;border-radius:10px;padding:14px;max-width:96vw;max-height:96vh}dialog::backdrop{background:#10222ee0}dialog img{display:block;max-width:90vw;max-height:82vh;object-fit:contain}dialog button{float:right;margin:6px}footer{color:#647783;padding:15px 4vw 30px}#visible-count{align-self:center;color:#5c717d;font-size:12px}article[hidden]{display:none}
@media(max-width:760px){.columns{grid-template-columns:1fr}.anchor{border-right:0}.anchor .tile{max-width:210px}h1{font-size:23px}}
"""

SCRIPT = """'use strict';
const cards=Array.from(document.querySelectorAll('article')), search=document.querySelector('#search');
let mode='all', current=-1;
function filter(){const query=search.value.toLocaleLowerCase();cards.forEach(c=>{c.hidden=(mode!=='all'&&c.dataset.group!==mode)||!c.textContent.toLocaleLowerCase().includes(query);c.classList.remove('active')});current=-1;document.querySelector('#visible-count').textContent=cards.filter(c=>!c.hidden).length+' 个链接';}
document.querySelectorAll('[data-filter]').forEach(b=>b.addEventListener('click',()=>{mode=b.dataset.filter;document.querySelectorAll('[data-filter]').forEach(x=>x.setAttribute('aria-pressed',String(x===b)));filter()}));search.addEventListener('input',filter);
const lightbox=document.querySelector('dialog');document.querySelectorAll('article img').forEach(img=>img.addEventListener('click',()=>{lightbox.querySelector('img').src=img.getAttribute('src');lightbox.showModal()}));lightbox.querySelector('button').addEventListener('click',()=>lightbox.close());
document.addEventListener('keydown',e=>{if(['INPUT','TEXTAREA'].includes(e.target.tagName)||lightbox.open)return;const step=['ArrowDown','j'].includes(e.key)?1:['ArrowUp','k'].includes(e.key)?-1:0;if(!step)return;e.preventDefault();const visible=cards.filter(c=>!c.hidden);if(!visible.length)return;current=Math.max(0,Math.min(visible.length-1,current+step));cards.forEach(c=>c.classList.remove('active'));visible[current].classList.add('active');visible[current].scrollIntoView({block:'start',behavior:'smooth'});});filter();
"""


def _image(src, label, *, local=False, order=""):
    src = (src if isinstance(src, str) and re.fullmatch(r"(?:proofs|shots)/[0-9]+/[A-Za-z0-9_-]+\.png", src) else "") if local else image_url(src)
    if not src:
        return ""
    return '<figure class="tile"><img src="{}" alt="{}" referrerpolicy="no-referrer" loading="lazy">{}<figcaption>{}</figcaption></figure>'.format(
        text(src), text(label), '<span class="order">{}</span>'.format(text(order)) if order else "", text(label))


def _sources(module):
    return module.get("sources", []) if isinstance(module, dict) and isinstance(module.get("sources", []), list) else []


def render_visual_report(data):
    run = data["run"]
    driver = run.get("driver", "fake")
    mode = run.get("plan", {}).get("run_mode", "dry")
    badge = "演练模式（线上未保存）" if mode == "dry" else ("真实提交 · 以各链接回读结果为准" if driver == "real" else "模拟运行（未操作真实店铺）")
    parts = []
    for card in data["cards"]:
        status = card["status"]
        group = "done" if status == "done" else "dry" if status == "dry" else "failed" if status in ("failed", "invalid", "attention", "pending", "running") else "skipped"
        label = ("已真实提交并回读确认" if driver == "real" else "模拟提交并回读确认") if status == "done" else (
            "演练核对通过（线上未保存）" if status == "dry" else {"failed": "失败", "attention": "待人工", "invalid": "不合格", "skipped": "跳过"}.get(status, "未完成"))
        before, after = card["before"], card["after"]
        old = next((urls[0] for urls in (_sources(before.get(m, {})) for m in ("images_34", "images_11")) if urls), "")
        anchor = '<h3>更换前 · 防串款对照</h3><p>{}</p><p class="muted">任务备注：{}</p>{}<h4>本地源素材首图</h4>{}'.format(
            text(card["title"] or "未读取到商品标题"), text(card["note"]), _image(old, "更换前旧首图") or '<p class="muted">旧首图未留证</p>',
            _image(card["source"], "本次源素材", local=True) if card["source"] else '<p class="muted">源素材缩略图不可用</p>')
        body = '<h3>更换后 · {}</h3>'.format("演练页面（线上未保存）" if status == "dry" else "独立回读状态")
        if not after:
            body += '<p class="muted">未采集到本次核对后的视觉证据；请参照业务结果及 Excel 报告。</p>'
        for module in ("images_34", "images_11", "long_image", "detail"):
            if module not in after:
                continue
            urls = _sources(after[module])
            shown = list(enumerate(urls)) if module != "detail" else [(i, urls[i]) for i in sorted({0, len(urls)-1}) if urls]
            body += '<h4>{} · {} 张</h4><div class="gallery">{}</div>'.format(text(MODULE_LABELS[module]), len(urls), "".join(
                _image(url, ("首片" if i == 0 else "尾片") if module == "detail" else "第 {} 张".format(i+1),
                       order=("首图 1" if i == 0 else str(i+1)) if module in ("images_34", "images_11") else "") for i, url in shown))
        video = after.get("video")
        if isinstance(video, dict):
            body += '<h4>主图视频 · 核对通过</h4><p>ID：{} · 类型：{}</p>'.format(text(video.get("videos", [])), text(video.get("types", [])))
        sku = after.get("sku_images")
        if isinstance(sku, dict):
            body += '<h4>SKU 图文配对</h4><div class="sku">{}</div><p class="badge">{}</p>'.format("".join(
                _image(row.get("url"), row.get("color", "")) or '<p>{} · 空图槽</p>'.format(text(row.get("color", "")))
                for row in sku.get("images", []) if isinstance(row, dict)),
                "规格/价格/库存未变" if sku.get("protection_verified") is True else "规格/价格/库存保护证据未采集")
        chart = after.get("size_chart")
        if isinstance(chart, dict) and isinstance(chart.get("headers"), list) and isinstance(chart.get("rows"), list):
            body += '<h4>商品尺寸表 · 核对值</h4><table><thead><tr>{}</tr></thead><tbody>{}</tbody></table>'.format(
                "".join('<th>{}</th>'.format(text(cell)) for cell in chart["headers"]),
                "".join('<tr>{}</tr>'.format("".join('<td>{}</td>'.format(text(cell)) for cell in row)) for row in chart["rows"] if isinstance(row, list)))
        if card["proofs"]:
            body += '<h4>千牛后台实景 · 点击放大{}</h4><div class="gallery proofs">{}</div>'.format(
                "（模拟占位图）" if driver != "real" else "", "".join(_image(src, Path(src).stem, local=True) for src in card["proofs"]))
        if status not in ("done", "dry", "skipped"):
            body += '<div class="error"><strong>{}</strong>{}</div>'.format(text(card["reason"]), "".join(
                '<p>{} · {} · {}</p>'.format(text(row.get("action", "")), text(row.get("error_type", "")), text(row.get("platform_text", row.get("reason", "")))) for row in card["failures"]))
        body += '<div class="gallery proofs">{}</div>'.format("".join(_image(src, "失败现场", local=True) for src in card["shots"]))
        if card["warnings"]:
            body += '<p class="muted">{}</p>'.format(text("；".join(card["warnings"])))
        parts.append('<article id="item-{}" data-group="{}"><h2><span>{} · {}</span><span class="badge {}">{}</span></h2><div class="columns"><aside class="anchor">{}</aside><section class="updated">{}</section></div></article>'.format(
            text(card["item_id"]), group, text(card["item_id"]), text(card["title"] or "标题未读取"), group, label, anchor, body))
    script_hash = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
    csp = "default-src 'none'; img-src 'self' https:; style-src 'unsafe-inline'; script-src 'sha256-{}'; connect-src 'none'; base-uri 'none'; form-action 'none'; object-src 'none'".format(script_hash)
    counts = data['counts']
    statistics = '成功 {} · 演练 {} · 失败/待人工 {} · 跳过 {}'.format(counts.get('done', 0), counts.get('dry', 0),
        sum(counts.get(s, 0) for s in ('failed', 'attention', 'invalid')), sum(counts.get(s, 0) for s in ('skipped', 'no_material')))
    return '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="{}"><title>可视化验收画报</title><style>{}</style></head><body><header><div class="eyebrow">TAOBAO TOOLBOX / ACCEPTANCE REVIEW</div><h1>可视化前后对比验收画报</h1><p>店铺：{} · {} · {}</p><span class="badge {}">{}</span><p>统计：{}</p></header><nav>{}<input id="search" type="search" placeholder="搜索宝贝 ID、标题或备注" aria-label="搜索链接"><span id="visible-count"></span></nav><main>{}</main><dialog><button type="button">关闭</button><img alt="验收现场放大" referrerpolicy="no-referrer" loading="lazy"></dialog><footer>↑ / ↓ 或 j / k 快速走查 · 图片按需显示；远程图片需要网络，实景快照随整个运行目录移动。</footer><script>{}</script></body></html>'.format(
        escape(csp, quote=True), STYLE, text(run.get("shop_name") or "未记录"), text(run["run_id"]), "真实模式" if driver == "real" else "模拟模式",
        "dry" if mode == "dry" else "", badge, text(statistics), "".join('<button type="button" data-filter="{}" aria-pressed="{}">{}</button>'.format(key, "true" if key == "all" else "false", value) for key, value in (
            ("all", "全部"), ("done", "成功"), ("dry", "演练"), ("failed", "失败与待人工"), ("skipped", "跳过"))), "".join(parts) or '<p>本次没有处理链接。</p>', SCRIPT)


def export_visual_report(store, run_id, run_dir=None):
    directory = run_directory(Path(store.path).parent / "runs", run_id) if run_dir is None else Path(run_dir).absolute()
    checked_path(directory.parent, directory, directory=True)
    target = checked_path(directory, directory / "visual_report.html")
    data = build_visual_data(store, run_id, directory)
    result = atomic_text(target, render_visual_report(data))
    from toolbox.report.summary_image import export_summary_card
    export_summary_card(directory, data)
    return result
