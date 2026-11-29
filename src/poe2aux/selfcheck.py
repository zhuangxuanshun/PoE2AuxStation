"""自检：逐项验证六大模块是否可用，输出人话结论。

`poe2aux --check` 调用；也是排查「为什么跑不起来」的第一站。
"""

from __future__ import annotations

import asyncio
import platform
import sys
from typing import Any

GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
DIM = "\033[2m"
RESET = "\033[0m"


def _supports_color() -> bool:
    # 注意：打包成无控制台 exe 后 sys.stdout 是 None，
    # 直接 sys.stdout.isatty() 会抛 AttributeError。
    from .core.stdio import isatty

    return isatty(sys.stdout) and not sys.platform.startswith("win")


def _safe_print(text: str = "") -> None:
    """print 的安全版：编码不支持时降级，绝不因为打印中文崩掉。

    Windows 控制台（尤其打包成 console=False 后接到管道时）可能用
    cp1252/GBK，直接 print 中文会抛 UnicodeEncodeError。
    窗口模式 exe 里 sys.stdout 可能直接是 None。
    """
    from .core.stdio import ensure_stdio

    ensure_stdio()
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "ascii"
        try:
            print(text.encode(enc, errors="replace").decode(enc, errors="replace"))
        except Exception:
            print(text.encode("ascii", errors="replace").decode("ascii"))
    except Exception:
        pass


def _mark(ok: bool | None) -> str:
    if not _supports_color():
        return {True: "[ OK ]", False: "[FAIL]", None: "[WARN]"}[ok]
    return {
        True: f"{GREEN}[ OK ]{RESET}",
        False: f"{RED}[FAIL]{RESET}",
        None: f"{YELLOW}[WARN]{RESET}",
    }[ok]


class Checker:
    def __init__(self) -> None:
        self.failures = 0
        self.warnings = 0
        self.lines: list[str] = []

    def report(self, name: str, ok: bool | None, detail: str = "") -> None:
        line = f"  {_mark(ok)} {name}" + (f" — {detail}" if detail else "")
        _safe_print(line)
        self.lines.append(line)
        if ok is False:
            self.failures += 1
        elif ok is None:
            self.warnings += 1

    def section(self, title: str) -> None:
        _safe_print(f"\n{title}")
        self.lines.append(f"\n{title}")


def _write_report(lines: list[str], ok: bool) -> str:
    """把自检结果写到日志文件。

    打包后的 exe 是 ``console=False``（不弹控制台），
    ``--check`` 的输出在 Windows 上会直接丢失，
    所以必须落盘，否则 CI 里根本看不到结果。
    """
    try:
        from .core.paths import log_dir

        path = log_dir() / "selfcheck.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return str(path)
    except Exception:
        return ""


def run_selfcheck() -> int:
    c = Checker()
    header = "=" * 66
    _safe_print(header)
    _safe_print("PoE2 国际服全能辅助台 · 自检")
    _safe_print(header)
    c.lines.extend([header, "PoE2 国际服全能辅助台 · 自检", header])

    c.section("运行环境")
    py_ok = sys.version_info >= (3, 12)
    c.report(
        "Python 版本",
        py_ok,
        f"{platform.python_version()}" + ("" if py_ok else "（需要 >= 3.12）"),
    )
    c.report("操作系统", True, f"{platform.system()} {platform.release()}")
    is_win = sys.platform.startswith("win")
    if not is_win:
        c.report(
            "Windows 专属功能",
            None,
            "当前非 Windows：全局热键 / 零焦点浮窗 / winsound / 托盘内存回收不可用，其余功能正常",
        )

    c.section("依赖库")
    for mod, label, required in [
        ("fastapi", "FastAPI", True),
        ("uvicorn", "uvicorn", True),
        ("httpx", "httpx", True),
        ("pydantic", "pydantic", True),
        ("rapidfuzz", "rapidfuzz（模糊匹配）", True),
        ("httpx_ws", "httpx-ws（Live WebSocket）", False),
        ("opencc", "OpenCC（繁简转换）", False),
        ("socksio", "socksio（SOCKS 代理）", False),
        ("pypac", "pypac（PAC 脚本）", False),
        ("webview", "pywebview（桌面窗口）", False),
        ("pystray", "pystray（托盘）", False),
        ("PIL", "Pillow（托盘图标）", False),
    ]:
        try:
            __import__(mod)
            c.report(label, True)
        except ImportError as exc:
            c.report(label, False if required else None, str(exc))

    c.section("配置与路径")
    try:
        from .core.config import get_config
        from .core.paths import config_path, data_dir, log_dir, static_dir

        cfg = get_config()
        c.report("配置加载", True, str(config_path()))
        c.report("数据目录", data_dir().exists(), str(data_dir()))
        c.report("日志目录", log_dir().exists(), str(log_dir()))
        static_ok = (static_dir() / "index.html").exists()
        c.report(
            "前端资源",
            static_ok,
            str(static_dir()) if static_ok else f"缺失 {static_dir()/'index.html'}",
        )
        c.report("服务器区域", True, f"{cfg.trade.realm} / 赛季 {cfg.trade.league}")
        c.report(
            "POESESSID",
            True if cfg.trade.poesessid.strip() else None,
            "已设置" if cfg.trade.poesessid.strip() else "未设置 —— 市集监控需要它，请在界面「设置」里填入",
        )
    except Exception as exc:
        c.report("配置加载", False, f"{type(exc).__name__}: {exc}")
        return _finish(c)

    c.section("三语词库与模糊对齐（catalog）")
    try:
        from .catalog.index import CatalogIndex
        from .catalog.models import SubtypeClass, subtype_compatible
        from .catalog.sources import read_seed
        from .catalog.translate import opencc_available, expand_slang, to_simplified

        c.report("OpenCC 繁简转换", True if opencc_available() else None,
                 "可用" if opencc_available() else "不可用，已降级为内置字表")
        c.report("繁→简", to_simplified("十字弓 細杖") == "十字弓 细杖", to_simplified("細杖"))
        slang = expand_slang("mb")
        c.report("玩家黑话别名", "Mageblood" in slang, f"mb → {', '.join(slang[:3])}")

        seed = {k: read_seed(k) for k in ("items", "stats", "static")}
        seed_ok = all(v is not None for v in seed.values())
        c.report("内置种子词库", seed_ok, "离线兜底可用" if seed_ok else "缺失")
        if seed_ok:
            idx = CatalogIndex(cfg.catalog)
            stats = idx.build({"global": seed, "tw": seed, "cn": seed})
            c.report("词库索引构建", stats.items > 0,
                     f"{stats.items} 物品 / {stats.stats} 词缀 / {stats.currencies} 通货")
            hit = idx.best_item("十字弓")
            c.report("模糊搜索", hit is not None, f"十字弓 → {hit.entry.name_en if hit else '无'}")
            # 三语对齐：同一条目应同时具备英/繁/简三个名字
            tri = next(
                (e for e in idx.items.values() if e.name_en and e.name_tw and e.name_cn), None
            )
            c.report(
                "三语对齐",
                tri is not None,
                f"{tri.name_en} / {tri.name_tw} / {tri.name_cn}" if tri else "没有三语齐全的条目",
            )
            # 跨端对齐不能靠「分组 + 序号」——各端条目数并不相同，
            # 必须按底子结构对齐。这里验证一条已知配对。
            from .catalog.align import align_entries

            pairs = align_entries(
                ["Leather Vest", "Smuggler Coat", "Corsair Coat"],
                ["皮革背心", "走私者外套", "海盜外套"],
                src_chinese=False,
                dst_chinese=True,
            )
            aligned_ok = pairs.get(0) == 0 and pairs.get(1) == 1
            c.report("跨端对齐（底子结构）", aligned_ok,
                     "Leather Vest ↔ 皮革背心" if aligned_ok else f"配对错误：{pairs}")
        guard = not subtype_compatible(SubtypeClass.CROSSBOW, SubtypeClass.SCEPTRE)
        c.report("子类型护栏", guard, "十字弓 ⊥ 细杖（正确拦截）" if guard else "护栏失效")
    except Exception as exc:
        c.report("词库模块", False, f"{type(exc).__name__}: {exc}")

    c.section("核心一 · 市集物价监控（trade）")
    try:
        from .trade.client import TradeClient
        from .trade.listings import PriceNormalizer, parse_listing, sort_listings
        from .trade.query import PriceRange, TradeQuery
        from .trade.rate_limiter import RateLimiter, parse_rule_spec

        rl = RateLimiter("selfcheck", cfg.rate_limit)
        rl.update_from_headers({
            "X-Rate-Limit-Rules": "Ip",
            "X-Rate-Limit-Ip": "8:10:60",
            "X-Rate-Limit-Ip-State": "1:10:0",
        })
        snap = rl.snapshot()
        c.report("X-Rate-Limit 解析", len(snap["usage"]) > 0,
                 f"配额 {snap['usage'][0]['max_hits']}/{snap['usage'][0]['window']}s，"
                 f"预留 {int(cfg.rate_limit.reserve_ratio*100)}% 给浏览器")

        q = TradeQuery(type_name="Crossbow", price=PriceRange(min_price=15, currency="divine"))
        body = q.to_official()
        c.report("查询构造", "query" in body and body["sort"] == {"price": "asc"},
                 f"{q.describe()}，最低价优先")
        c.report("高价精准筛选", q.high_value_mode, "≥8 神圣 → 服务端精准筛选")

        nz = PriceNormalizer()
        fake = [
            {"id": "a", "listing": {"price": {"amount": 1, "currency": "mirror"},
             "account": {"name": "x"}, "whisper": "", "indexed": ""},
             "item": {"name": "A", "typeLine": "T"}},
            {"id": "b", "listing": {"price": {"amount": 400, "currency": "chaos"},
             "account": {"name": "y"}, "whisper": "", "indexed": ""},
             "item": {"name": "B", "typeLine": "T"}},
        ]
        ls = [parse_listing(e, normalizer=nz) for e in fake]
        ordered = sort_listings([x for x in ls if x])
        c.report("跨币种最低价排序", ordered[0].listing_id == "b",
                 " < ".join(f"{x.price.display()}" for x in ordered))
        TradeClient(cfg)
        c.report("市集客户端", True, f"目标 {cfg.trade.realm}")
    except Exception as exc:
        c.report("市集模块", False, f"{type(exc).__name__}: {exc}")

    c.section("核心二 · 金币倒货计算（gold）")
    try:
        from .gold.flipper import DEFAULT_NPC_GOLD_PRICES, GoldFlipper
        from .gold.rates import CurrencyQuote, RateBook

        book = RateBook()
        for k, dv, listed in [("divine", 1.0, 500), ("chaos", 1 / 220, 2000),
                              ("exalted", 1 / 180, 1500), ("transmute", 1 / 1200, 3000),
                              ("gold", 1 / 2_000_000, 99999)]:
            book.upsert(CurrencyQuote(key=k, name_en=k, divine_value=dv, listed=listed, source="selfcheck"))
        flip = GoldFlipper(cfg)
        routes = flip.compute(book, cfg.gold)
        c.report("NPC 盘口表", len(DEFAULT_NPC_GOLD_PRICES) > 0, f"{len(DEFAULT_NPC_GOLD_PRICES)} 种通货")
        c.report("套利路线计算", True,
                 f"{len(routes)} 条满足 ROI≥{cfg.gold.min_roi_pct}%"
                 + (f"，最佳每万金币 {routes[0].gold_efficiency:+.4f} div" if routes else ""))
        has2 = any(r.hops == 2 for r in routes)
        has3 = any(r.hops == 3 for r in routes)
        c.report("2 步直倒 / 3 步闭环", True,
                 f"2步 {'有' if has2 else '无'} · 3步 {'有' if has3 else '无（可调高预算或降低 ROI 门槛）'}")
    except Exception as exc:
        c.report("金币模块", False, f"{type(exc).__name__}: {exc}")

    c.section("核心三 · 热键秒查编年史（hotkey）")
    try:
        from .hotkey.item_parser import parse_item
        from .hotkey.manager import parse_combo
        from .hotkey.wiki_lookup import pool_page_count, resolve_targets

        combo = parse_combo(cfg.hotkey.item_page)
        c.report("热键组合解析", combo is not None, f"{cfg.hotkey.item_page} → {combo}")

        sample = ("Item Class: Body Armours\nRarity: Rare\nDread Shelter\nAdvanced Vaal Cuirass\n"
                  "--------\nArmour: 412\nEnergy Shield: 56\n--------\nItem Level: 82\n"
                  "--------\n+95 to maximum Life\n--------\nCorrupted")
        item = parse_item(sample)
        c.report("英文物品解析", item is not None,
                 f"{item.display_name} · {item.defence_label} · 腐化={item.is_corrupted}" if item else "失败")
        cn = parse_item("物品类别: 头盔\n稀有度: 稀有\n啥\n羽饰头冠\n--------\n能量护盾: 120\n--------\n物品等级: 81")
        c.report("简中物品解析", cn is not None, f"{cn.display_name} · {cn.defence_label}" if cn else "失败")
        if item:
            tg = resolve_targets(item, cfg.catalog.primary_lang)
            c.report("词缀池映射", "ModifiersCalc" in tg["modifiers"].url,
                     tg["modifiers"].url.rsplit("/", 1)[-1])
        c.report("poe2db 页面覆盖", pool_page_count() >= 63, f"{pool_page_count()} 个防御/底子词缀池页面")
        c.report("全局热键可用性", True if is_win else None,
                 "Win32 RegisterHotKey" if is_win else "非 Windows：可用界面「手动解析」替代")

        # 中文剪贴板必须能翻回官方英文名，否则市集查询搜不到东西。
        # 用「原罪 / Original Sin」做样本：种子词库与官方三端都收录它，
        # 繁简完全一致，两条数据路径都能验证。
        from .hotkey.service import HotkeyService

        svc = HotkeyService(cfg, idx, on_result=None)
        tw_clip = "物品類別: 戒指\n稀有度: 獨特\n原罪\n戒指\n--------\n物品等級: 82"
        rec = svc.lookup_text("item_page", tw_clip)
        c.report("中文剪贴板 → 官方英文名", rec.ok and rec.trade_name == "Original Sin",
                 f"原罪 → {rec.trade_name or '（未解析）'}")
        rule = svc.build_monitor_rule(0)
        qname = (rule or {}).get("query_data", {}).get("name", "")
        c.report("市集查询用英文名", qname == "Original Sin", f"name={qname or '（空）'}")

        # poe2db 的 /cn/ /tw/ /us/ 三个分站各用自己的语言，
        # slug 必须是该语言的名字 —— 用中文名开英文页必然 404。
        # 用「魔血 / Mageblood」做样本：繁中叫魔血，简中官方叫法师之血，英文 Mageblood。
        from .hotkey.wiki_lookup import localized_term

        mb_item = parse_item("物品類別: 腰帶\n稀有度: 獨特\n魔血\n實用腰帶\n--------\n物品等級: 82")
        term_cn = localized_term(mb_item, "zh_cn", idx)
        term_tw = localized_term(mb_item, "zh_tw", idx)
        term_en = localized_term(mb_item, "en", idx)
        lang_ok = (
            term_cn
            and term_tw
            and term_en
            and term_cn != term_tw
            and all(ord(ch) < 0x2E80 for ch in term_en)
        )
        c.report(
            "poe2db 分站语言名",
            lang_ok,
            f"cn={term_cn} / tw={term_tw} / en={term_en}",
        )
    except Exception as exc:
        c.report("热键模块", False, f"{type(exc).__name__}: {exc}")

    c.section("浮窗与提示音（overlay / notify）")
    try:
        import io
        import wave

        from .notify.sound import SOUND_STYLES, build_wav
        from .overlay.bar import OverlayBar

        data = build_wav("gold_bell", 70)
        with wave.open(io.BytesIO(data)) as wf:
            frames, rate = wf.getnframes(), wf.getframerate()
        c.report("三音阶金铃合成", len(data) > 0,
                 f"{frames/rate:.2f}s / {rate}Hz / {len(data):,} 字节内存波形")
        c.report("音效风格", len(SOUND_STYLES) >= 3, "、".join(SOUND_STYLES))
        quiet = build_wav("gold_bell", 0)
        c.report("音量 0 静音", len(quiet) == 0, "0% 不产生波形")
        bar = OverlayBar(cfg)
        # 故意按「贵的在前」喂进去，验证浮窗自己会重排到最低价优先
        bar.set_cards([
            {"listing_id": "a", "title": "贵的", "price": {"display": "30 神圣石"}, "sort_value": 30.0},
            {"listing_id": "b", "title": "便宜的", "price": {"display": "5 神圣石"}, "sort_value": 5.0},
        ])
        st = bar.state()
        cheapest_first = st["total"] == 2 and st["index"] == 1 and st["card"]["title"] == "便宜的"
        c.report("浮窗最低价优先 + 分页", cheapest_first,
                 f"◀ {st['index']}/{st['total']} ▶，当前显示「{st['card']['title']}」")
        c.report("零焦点浮窗", True if is_win else None,
                 "TOPMOST|TOOLWINDOW|NOACTIVATE" if is_win else "非 Windows：界面内可预览")
    except Exception as exc:
        c.report("浮窗/提示音模块", False, f"{type(exc).__name__}: {exc}")

    c.section("网络适配（network）")
    try:
        from .net.proxy import coerce_proxy_url, normalize_url, resolve_proxy

        res = resolve_proxy(cfg.network)
        c.report(f"代理档位「{cfg.network.mode}」", True,
                 f"{res.proxy_url or '直连'}（{res.source}）— {res.detail}")
        c.report("localhost 规范化",
                 normalize_url("http://localhost:8731/x") == "http://127.0.0.1:8731/x",
                 "localhost → 127.0.0.1，消除 ::1 卡顿")
        c.report("代理地址补全", coerce_proxy_url("127.0.0.1:7897") == "http://127.0.0.1:7897",
                 "支持 HTTP / SOCKS5 / PAC")
    except Exception as exc:
        c.report("网络模块", False, f"{type(exc).__name__}: {exc}")

    c.section("服务与外壳（server / desktop）")
    try:
        from .server.app import create_app
        from .server.context import AppContext

        app = create_app(AppContext())
        routes = [r for r in app.routes if getattr(r, "path", "").startswith("/api")]
        c.report("FastAPI 路由", len(routes) > 30, f"{len(routes)} 个 API 端点")
        has_sse = any(getattr(r, "path", "") == "/api/events" for r in app.routes)
        c.report("SSE 实时推送", has_sse, "/api/events")

        from .desktop.shell import find_free_port
        from .desktop.single_instance import SingleInstance, memory_usage_mb

        port = find_free_port("127.0.0.1", cfg.desktop.port)
        c.report("端口可用", True, f"{port}" + ("" if port == cfg.desktop.port else f"（{cfg.desktop.port} 被占用，已顺延）"))
        guard = SingleInstance("poe2aux-selfcheck")
        got = guard.acquire()
        guard.release()
        c.report("单实例互斥", got, "命名互斥量" if is_win else "文件锁（开发期）")
        mem = memory_usage_mb()
        c.report("内存统计", mem is not None, f"当前 {mem:.0f} MB" if mem else "不可用")
    except Exception as exc:
        c.report("服务/外壳模块", False, f"{type(exc).__name__}: {exc}")

    c.section("无控制台模式兼容（windowed exe）")
    # 打包成 console=False 的 exe 时 sys.stdout/stderr 是 None，
    # uvicorn 的 ColourizedFormatter 会 sys.stdout.isatty() 崩掉。
    # 这条路径自检不覆盖的话，打包流水线全绿、发到用户手上才炸 ——
    # 2026-11-29 就这么漏出去过一版。
    try:
        from .core.stdio import force_utf8_stdio

        saved_out, saved_err = sys.stdout, sys.stderr
        results: list[tuple[bool | None, str, str]] = []
        try:
            # 关键：此时 stdout/stderr 真的为 None，模拟 windowed exe
            sys.stdout = None
            sys.stderr = None
            force_utf8_stdio()
            results.append(
                (
                    sys.stdout is not None and sys.stderr is not None,
                    "标准流兜底",
                    "stdout/stderr 为 None 时自动替换为 devnull 流",
                )
            )
            results.append(
                (
                    sys.stdout.isatty() is False,
                    "devnull 流 isatty",
                    "无控制台时恒为 False（不产生 ANSI 颜色码）",
                )
            )

            # 崩溃点就在这里：uvicorn 建 Config 时会 sys.stdout.isatty()
            import uvicorn

            from .desktop.shell import find_free_port

            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=find_free_port("127.0.0.1", cfg.desktop.port + 30),
                log_level="warning",
                access_log=False,
            )
            results.append((True, "uvicorn 无控制台启动", "不依赖 sys.stdout 存在"))
        finally:
            sys.stdout, sys.stderr = saved_out, saved_err

        for ok, name, detail in results:
            c.report(name, ok, detail)
    except Exception as exc:
        c.report("无控制台模式兼容", False, f"{type(exc).__name__}: {exc}")

    return _finish(c)


def _finish(c: Checker) -> int:
    header = "=" * 66
    if c.failures == 0 and c.warnings == 0:
        summary = "自检全部通过。"
    elif c.failures == 0:
        summary = f"自检通过，{c.warnings} 项提示（多为非 Windows 平台的预期降级）。"
    else:
        summary = f"自检发现 {c.failures} 项失败、{c.warnings} 项提示。请先解决标记 [FAIL] 的项。"
    _safe_print("\n" + header)
    _safe_print(summary)
    _safe_print(header)

    c.lines.extend(["", header, summary, header])
    path = _write_report(c.lines, c.failures == 0)
    if path:
        _safe_print(f"自检报告已写入：{path}")

    return 1 if c.failures else 0


if __name__ == "__main__":
    raise SystemExit(run_selfcheck())
