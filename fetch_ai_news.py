#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI news fetch + filter (news search + RSS, no X login required)

规则:
1. 信源独立配置: sources.json, 增删信源不用改主逻辑。
2. 超时与重试: Scrapling 纯 HTTP 抓取, 单源超时 20 秒, 失败重试 2 次
   (间隔 3 秒); 仍失败则记录原因并跳过, 继续其他源, 不阻塞整轮。
3. 过滤与配额 (每轮入库总计 <= 8 条):
   - DeepMind / Hugging Face 博客: 高优先级官方源, 新增全收。
   - Hacker News 首页: 仅 AI / 大模型 / 开源工具 / Agent / AI 硬件与端侧
     相关, 剔除非 AI 内容, 每次最多 3 条。
   - arXiv cs.AI: 严格筛选 (评分 >= 4, 须含机构/开源代码/应用信号的
     组合), 每次最多 2 条; 优先知名机构出品、附带开源代码或项目主页、
     或有明显应用落地价值的论文, 过滤纯理论推导。
   - 时效窗: 只取发布时间在 72 小时内的条目; 超过 72 小时的旧条目
     每轮由时效窗过滤, 不入选 (冷启动不回填旧闻, 之后每轮只取真正的新内容)。
   - 跨源同事件去重: 同一事件多源出现时合并为一条, 以官方博客为主源,
     其余来源记入 merged_from (链接保留); 在配额分配前合并, 合并后不
     单独占配额。判定规则: 规范化后同一链接; 或标题显著词子集 /
     标题 Jaccard >= 0.4 / 共有具体型号名 (长度>=5、非模型家族名)
     出现在标题里 (含摘要措辞不同但指向同一实体的情况); 通用词
     (bench / language / voice 等)、厂商名、模型家族名 (DeepSeek /
     Qwen 等) 单独出现不足以合并; 版本号签名无交集时不合并。
     脚本是第一层, 推送时 agent 再对候选条目做一次语义级人工复核。
4. 去重边界: seen.json 只记录最终入选并确认入库的条目; 配额截断的
   候补、过期条目一律不进 seen.json。脚本本轮只读 seen.json 做去重、
   不写 seen.json; 确认入库后由 --mark-seen 按归档文件补记 (见下)。
   每次运行的原始记录与筛选结果按日期归档到
   archive/YYYY-MM-DD/run-HHMMSS.json; fetch_status.log 记最近抓取状态。
5. 真实性: 本脚本只存原文 (标题/摘要/链接/发布时间), 中文总结在推送时
   由 agent 按原文做, 不编造跑分或参数。官方源条目 RSS 摘要过短/为空时,
   顺原链接用纯 HTTP 补抓正文 (每轮最多 8 篇, 空摘要优先); 未读到正文的
   标注「仅基于 RSS 摘要」。

运行: python fetch_ai_news.py
确认写入空间后记 seen:
  python fetch_ai_news.py --mark-seen <归档文件>
新闻搜索补漏条目确认写入空间后记 seen:
  python fetch_ai_news.py --mark-urls <url 列表 JSON 文件>
  (文件格式: [{"url": ..., "title": ..., "source": ...}, ...])
"""

import html
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.abspath(__file__))
SH_TZ = ZoneInfo("Asia/Shanghai")
PROXY = os.environ.get("HTTPS_PROXY", "")

SOURCES_FILE = os.path.join(BASE, "sources.json")
SEEN_FILE = os.path.join(BASE, "seen.json")
STATUS_LOG = os.path.join(BASE, "fetch_status.log")
ARCHIVE_DIR = os.path.join(BASE, "archive")

# ---------------------------------------------------------------- 关键词
# HN 过滤: 命中即视为 AI 相关 (短词用词界匹配, 避免 "ai" 误中 said/again)
HN_KEYWORDS = [
    "ai", "artificial intelligence", "llm", "large language model",
    "gpt", "claude", "gemini", "deepseek", "qwen", "llama", "mistral",
    "grok", "agent", "agentic", "mcp", "rag", "transformer", "diffusion",
    "vision-language", "multimodal", "open source", "open-source",
    "open weights", "fine-tun", "distill", "quantiz", "inference",
    "training", "reasoning", "robot", "gpu", "tpu", "npu", "on-device",
    "edge ai", "tts", "text-to-speech", "speech", "embedding",
    "benchmark", "sota", "state-of-the-art", "neural", "deep learning",
    "machine learning", "foundation model", "token", "context window",
    "vibe coding", "copilot", "大模型", "人工智能", "智能体", "开源",
    "推理", "训练", "机器人", "端侧", "芯片", "算力", "语音", "视觉",
    "多模态", "微调", "蒸馏", "量化", "向量", "知识库", "具身智能",
    "quantum", "post-quantum", "open-weight", "text-to-image",
    "image generation", "video generation",
]

# arXiv 评分信号
ARXIV_INSTITUTIONS = [
    "openai", "google", "deepmind", "meta", "microsoft", "anthropic",
    "bytedance", "alibaba", "deepseek", "tencent", "baidu", "huawei",
    "nvidia", "stanford", "mit", "berkeley", "cmu", "oxford",
    "cambridge", "eth zurich", "清华", "北京大学", "上海交通大学",
    "浙江大学", "中科院", "中国科学院", "tsinghua", "peking university",
]
ARXIV_CODE_SIGNALS = [
    "github.com", "code is available", "open-source", "open source",
    "project page", "huggingface.co", "开源代码", "代码开源",
]
ARXIV_APPLIED_SIGNALS = [
    "system", "deployment", "benchmark", "sota", "state-of-the-art",
    "real-world", "application", "tool use", "robot", "agent",
    "应用", "系统", "落地", "评测", "部署",
]
ARXIV_THEORY_SIGNALS = [
    "convergence", "theoretical analysis", "proof", "theorem",
    "收敛性", "理论证明", "纯理论",
]

# 重磅发布信号 (RSS 摘要过短时才触发补抓正文)
MAJOR_RELEASE_SIGNALS = [
    "release", "releases", "launch", "introduces", "introducing",
    "announcing", "new model", "open-source", "发布", "推出", "首发",
    "开源", "新模型",
]

FULLTEXT_MIN_SUMMARY_CHARS = 200
FULLTEXT_MAX_PER_RUN = 8
RAW_STORE_CAP_PER_SOURCE = 100
ARXIV_MIN_SCORE = 4
FRESHNESS_WINDOW_HOURS = 72


def parse_pubdate(raw):
    """解析 RSS/Atom 发布时间, 失败返回 None (视为无法判断, 按新鲜处理)。"""
    if not raw:
        return None
    raw = raw.strip()
    try:
        from email.utils import parsedate_to_datetime
        dt = parsedate_to_datetime(raw)
        if dt is not None:
            return dt
    except (TypeError, ValueError):
        pass
    try:
        iso = raw.replace("Z", "+00:00")
        return datetime.fromisoformat(iso)
    except ValueError:
        return None


# ---------------------------------------------------------------- 工具
def now_sh():
    return datetime.now(SH_TZ)


def log_line(msg):
    print(msg, flush=True)


def load_json(path, default):
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def norm_title(title):
    t = title.lower()
    t = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def clean_text(raw):
    if not raw:
        return ""
    s = html.unescape(raw)
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def localname(tag):
    return tag.split("}", 1)[-1] if "}" in tag else tag


def parse_rss(xml_text):
    """解析 RSS 2.0 / Atom, 返回 [{title, link, summary, published}]。"""
    items = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise ValueError(f"RSS 解析失败: {e}")
    for el in root.iter():
        if localname(el.tag) not in ("item", "entry"):
            continue
        fields = {}
        for child in el:
            name = localname(child.tag)
            if name in ("title", "description", "summary", "pubDate",
                        "published", "updated", "guid", "id", "link"):
                if name == "link" and child.get("href"):
                    fields["link"] = child.get("href")
                elif child.text:
                    fields.setdefault(name, child.text.strip())
        title = fields.get("title", "")
        link = fields.get("link", "")
        summary = clean_text(
            fields.get("description") or fields.get("summary") or "")
        published = (fields.get("pubDate") or fields.get("published")
                     or fields.get("updated") or "")
        if title and link:
            items.append({
                "title": clean_text(title),
                "link": link.strip(),
                "summary": summary[:2000],
                "published": published,
            })
    return items


# ---------------------------------------------------------------- 抓取
def fetch_with_retry(url, timeout, retries, interval):
    """返回 (ok, content_or_error, attempts)。"""
    from scrapling.fetchers import Fetcher
    kwargs = {"timeout": timeout}
    if PROXY:
        kwargs["proxy"] = PROXY
    last_err = ""
    for attempt in range(1, retries + 2):
        try:
            page = Fetcher.get(url, **kwargs)
            status = getattr(page, "status", None)
            if status is not None and status != 200:
                last_err = f"HTTP {status}"
                raise RuntimeError(last_err)
            # 注意: Response 是已解析的 Selector, page.text 是正文抽取结果
            # (RSS 这类 XML 会是空串); 原始字节在 page.body 里
            raw = page.body
            if isinstance(raw, (bytes, bytearray)):
                return True, bytes(raw).decode("utf-8", errors="replace"), attempt
            return True, str(raw), attempt
        except Exception as e:  # noqa: BLE001 - 记录原因后重试/跳过
            last_err = str(e) or repr(e)
            log_line(f"    尝试 {attempt} 失败: {last_err[:200]}")
            if attempt <= retries + 1 and attempt < retries + 2:
                time.sleep(interval)
    return False, last_err, retries + 1


# ---------------------------------------------------------------- 筛选
def hn_match(item):
    text = f"{item['title']} {item['summary']}".lower()
    hits = []
    for kw in HN_KEYWORDS:
        kl = kw.lower()
        if len(kl) <= 3:
            if re.search(r"\b" + re.escape(kl) + r"\b", text):
                hits.append(kw)
        elif kl in text:
            hits.append(kw)
    return hits


def arxiv_score(item):
    text = f"{item['title']} {item['summary']}".lower()
    inst = [k for k in ARXIV_INSTITUTIONS if k.lower() in text]
    code = [k for k in ARXIV_CODE_SIGNALS if k.lower() in text]
    applied = [k for k in ARXIV_APPLIED_SIGNALS if k.lower() in text]
    theory = [k for k in ARXIV_THEORY_SIGNALS if k.lower() in text]
    score = 2 * len(inst) + 2 * len(code) + 1 * len(applied) - 2 * len(theory)
    reasons = []
    if inst:
        reasons.append("机构: " + "、".join(inst[:3]))
    if code:
        reasons.append("开源/代码: " + "、".join(code[:2]))
    if applied:
        reasons.append("应用信号: " + "、".join(applied[:3]))
    if theory:
        reasons.append("理论倾向扣分: " + "、".join(theory[:2]))
    return score, reasons


def is_major_release(item):
    text = f"{item['title']} {item['summary']}".lower()
    return any(k.lower() in text for k in MAJOR_RELEASE_SIGNALS)


# ---------------------------------------------------------------- 跨源同事件去重
MERGE_STOPWORDS = {
    # 通用词不算事件标识 (单个共有通用词不足以合并, 如 bench / language)
    "ai", "model", "models", "new", "blog", "release", "releases",
    "launch", "launches", "introducing", "introduces", "welcome",
    "open", "source", "device", "devices", "intelligence",
    "artificial", "the", "a", "an", "and", "for", "with", "from",
    "how", "what", "why", "your", "our", "this", "that", "into",
    "over", "under", "using", "via", "vs", "part", "series", "update",
    "updates", "guide", "announcing", "today", "week", "year",
    "research", "paper", "papers", "code", "coding", "data", "system", "systems",
    "work", "based", "bench", "benchmark", "language", "vision",
    "learning", "neural", "network", "networks", "evaluation",
    "leaderboard", "generation", "generative", "multimodal", "training",
    "reasoning", "agent", "agents", "agentic", "speech", "image", "images",
    "video", "text", "dataset", "performance", "efficient", "context",
    "token", "tokens", "world", "real", "human", "novel", "large",
    "small", "fast", "distributed", "graph", "health", "cell",
    "science", "scientific", "multi",
    # "multi" 是通用前缀 (multi-agent / multi-satellite / multi-scale),
    # 单独出现不代表同一事件 (2026-12-08: 曾把 MASS 误并入 AgentEOS-Bench)
    # 以下通用词也不算事件标识 (领域常见词, 单独出现不代表同一事件)
    "voice", "audio", "english", "multilingual", "chinese", "japanese",
    "french", "german", "spanish", "hindi", "product", "products",
    "chat", "search", "web", "app", "apps", "api", "cloud", "mobile",
    "computer", "software", "hardware", "chip", "chips", "server",
    "platform", "user", "users", "team", "company", "service",
    "services", "enterprise", "business", "industry", "community",
    "official", "latest", "first", "top", "best",
    # 厂商名也不算事件标识 (同一厂商的不同发布不能只凭厂商名合并)
    "google", "microsoft", "meta", "apple", "amazon", "openai",
    "anthropic", "alibaba", "tencent", "baidu", "bytedance",
    "deepmind", "huggingface",
}

# 模型家族名: 横跨多次发布的系列名, 不能只凭它判定同事件
# (如 DeepSeek R1 与 DeepSeek V4 是两次发布; 具体型号名如 cellgemma 不在此列)
MODEL_FAMILY_NAMES = {
    "deepseek", "qwen", "llama", "gemini", "claude", "gpt", "mistral",
    "kimi", "glm", "grok", "phi", "gemma", "llama", "chatgpt",
}


def event_tokens(title, summary=""):
    """标题分词: 小写, 按非字母数字切分, 再拆字母/数字边界 (qwen4 -> qwen, 4)。
    返回 (标题词元, 显著词元, 标题显著词元); 显著词元取自标题 + 摘要前 300 字,
    显著 = 长度>=4 的字母词且不在停用表 (通用词/厂商名不算事件标识)。"""
    def tokenize(text):
        raw = re.findall(r"[a-z0-9\u4e00-\u9fff]+", text.lower())
        out = []
        for tok in raw:
            out.extend(re.findall(r"[a-z\u4e00-\u9fff]+|\d+", tok))
        return out
    title_tokens = tokenize(title)
    all_tokens = title_tokens + tokenize(summary[:300])
    distinctive = [t for t in all_tokens
                   if re.search(r"[a-z]", t) and len(t) >= 4
                   and t not in MERGE_STOPWORDS]
    title_distinctive = [t for t in title_tokens
                         if re.search(r"[a-z]", t) and len(t) >= 4
                         and t not in MERGE_STOPWORDS]
    return title_tokens, distinctive, title_distinctive


def normalize_url(url):
    """规范化链接: 去查询参数与锚点、主机小写、去末尾斜杠, 用于同事件判定。"""
    try:
        from urllib.parse import urlparse, urlunparse
        p = urlparse(url)
        path = p.path.rstrip("/") or "/"
        return urlunparse((p.scheme.lower(), p.netloc.lower(),
                           path, "", "", ""))
    except Exception:  # noqa: BLE001 - 兜底: 简单去掉查询与锚点
        return url.split("?")[0].split("#")[0].rstrip("/")


def version_signatures(title_tokens):
    """标题里的版本号签名: 全部数字片段 (如 qwen4->4, v4.1->4,1, R1->1)。
    两边签名都非空且无交集时, 视为不同版本, 不合并。"""
    sigs = set()
    for t in title_tokens:
        sigs.update(re.findall(r"\d+", t))
    return sigs


def merge_same_event(selected, config):
    """同一事件多源出现时合并为一条, 以配置顺序在前的来源为主源
    (官方博客在前)。返回 (合并后列表, 合并记录)。"""
    order = {s["id"]: i for i, s in enumerate(config.get("sources", []))}
    kept = []
    merges = []
    for item in selected:
        tokens, distinctive, title_distinctive = event_tokens(
            item["title"], item.get("summary", ""))
        match = None
        # 规则 0: 规范化后同一链接 = 同一事件
        norm = normalize_url(item["link"])
        for k in kept:
            if normalize_url(k["link"]) == norm:
                match = k
                break
        if match is None:
            for k in kept:
                ktokens, kdistinctive, ktitle_distinctive = event_tokens(
                    k["title"], k.get("summary", ""))
                shared = set(distinctive) & set(kdistinctive)
                if not shared:
                    continue
                # 同事件判定 (须同时满足):
                # (1) 下列其一: 较短标题的显著词是较长标题显著词的子集
                #     (如 HN 标题基本就是模型名 "Qwen4-35B-A3B"), 或标题词元
                #     Jaccard >= 0.4 (近乎同一标题的转载), 或共有显著词
                #     (长度>=5、非模型家族名) 出现在至少一方的标题里
                #     (摘要措辞不同但指向同一实体, 如标题未提模型名、
                #     正文提到的情况; 单个共有通用词如 bench / language
                #     不足以合并);
                # (2) 版本号不冲突: 两边标题的版本号签名都非空且无交集时
                #     不合并 (如 Qwen 4 与 Qwen 2.5、DeepSeek R1 与 V4)。
                small, big = (title_distinctive, ktitle_distinctive) \
                    if len(title_distinctive) <= len(ktitle_distinctive) \
                    else (ktitle_distinctive, title_distinctive)
                jac = (len(set(tokens) & set(ktokens)) /
                       max(1, len(set(tokens) | set(ktokens))))
                strong = {t for t in shared
                          if len(t) >= 5 and t not in MODEL_FAMILY_NAMES}
                in_title = bool(strong & (set(tokens) | set(ktokens)))
                sigs = version_signatures(tokens)
                ksigs = version_signatures(ktokens)
                version_ok = not (sigs and ksigs and not (sigs & ksigs))
                if ((small and set(small) <= set(big)) or jac >= 0.4
                        or in_title) and version_ok:
                    match = k
                    break
        if match is None:
            item.setdefault("merged_from", [])
            kept.append(item)
            continue
        # 主源取配置顺序在前的; 否则把当前条目并入已保留的条目
        if order.get(item["source"], 99) < order.get(match["source"], 99):
            item.setdefault("merged_from", []).append({
                "source": match["source"],
                "source_name": match["source_name"],
                "title": match["title"], "link": match["link"],
            })
            item["merged_from"].extend(match.get("merged_from", []))
            kept[kept.index(match)] = item
            merges.append({"kept": item["title"], "merged": match["title"],
                           "kept_source": item["source"],
                           "merged_source": match["source"]})
            log_line(f"    同事件合并: 「{match['title'][:30]}...」并入"
                     f"「{item['title'][:30]}...」({item['source']} 为主源)")
        else:
            match.setdefault("merged_from", []).append({
                "source": item["source"],
                "source_name": item["source_name"],
                "title": item["title"], "link": item["link"],
            })
            merges.append({"kept": match["title"], "merged": item["title"],
                           "kept_source": match["source"],
                           "merged_source": item["source"]})
            log_line(f"    同事件合并: 「{item['title'][:30]}...」并入"
                     f"「{match['title'][:30]}...」({match['source']} 为主源)")
    return kept, merges


def fetch_fulltext(url, timeout, retries, interval):
    """补抓正文: 用 readability-lxml 抽正文 (去导航/页脚/CSS), 失败返回 None。
    注意: readability-lxml 0.9 声明要 cssselect<1.4, 但实测与 scrapling
    要求的 cssselect 1.6.0 共存工作正常 (2026-12-04 验证, 两库均可用)。"""
    ok, content, _ = fetch_with_retry(url, timeout, retries, interval)
    if not ok:
        return None
    try:
        from readability import Document
        text = clean_text(Document(content).summary())
        # 去掉正文开头残留的 CSS/属性碎片 (如 ":last-child]:mb-0\"> ")
        head = text[:60]
        if "]:" in head or head[:1] in (".", ":", "}", "{", '"'):
            cut = re.search(r"[>}]\s+", text[:160])
            if cut:
                text = text[cut.end():]
        return text[:3000] if len(text) > 100 else None
    except Exception:  # noqa: BLE001 - 抽取失败按未读到正文处理
        return None


# ---------------------------------------------------------------- 主流程
def main():
    t0 = time.time()
    run_dt = now_sh()
    run_id = run_dt.strftime("%H%M%S")
    date_str = run_dt.strftime("%Y-%m-%d")
    log_line(f"[{run_dt.strftime('%Y-%m-%d %H:%M:%S')} CST] AI 热点抓取开始 "
             f"(run {run_id}, 时区 Asia/Shanghai)")

    config = load_json(SOURCES_FILE, {})
    fetch_cfg = config.get("fetch", {})
    timeout = fetch_cfg.get("timeout_seconds", 20)
    retries = fetch_cfg.get("retries", 2)
    interval = fetch_cfg.get("retry_interval_seconds", 3)
    total_quota = config.get("run_quota_total", 8)

    seen = load_json(SEEN_FILE, {"urls": {}, "titles": {}})
    seen_urls = seen.get("urls", {})
    seen_titles = seen.get("titles", {})

    archive = {
        "run_at": run_dt.isoformat(),
        "run_id": run_id,
        "config_version": config.get("version"),
        "sources": {},
        "raw": {},
        "selected": [],
        "quota_cut_candidates": [],
    }

    selected = []
    picked_all = []
    # 注意: 本轮不写 seen.json; 确认入库后用 --mark-seen 补记
    # (去重边界: 只有最终入选并写入空间的条目才进 seen.json)

    for src in config.get("sources", []):
        sid = src["id"]
        log_line(f"  源 {sid} ({src['name']}): {src['url']}")
        ok, content, attempts = fetch_with_retry(
            src["url"], timeout, retries, interval)
        src_report = {"status": "ok" if ok else "failed",
                      "attempts": attempts, "fetched": 0, "new": 0,
                      "selected": 0, "error": None}
        if not ok:
            src_report["error"] = content[:500]
            log_line(f"    ✗ 失败 (尝试 {attempts} 次), 已跳过, 原因: "
                     f"{content[:200]}")
            archive["sources"][sid] = src_report
            continue
        try:
            items = parse_rss(content)
        except ValueError as e:
            src_report["status"] = "failed"
            src_report["error"] = str(e)
            log_line(f"    ✗ 解析失败, 已跳过: {e}")
            archive["sources"][sid] = src_report
            continue
        src_report["fetched"] = len(items)
        archive["raw"][sid] = items[:RAW_STORE_CAP_PER_SOURCE]
        log_line(f"    ✓ 成功 (尝试 {attempts} 次), 抓到 {len(items)} 条")

        # 去重: URL + 标题双重
        fresh = []
        for it in items:
            if it["link"] in seen_urls:
                continue
            nt = norm_title(it["title"])
            if nt and nt in seen_titles:
                continue
            fresh.append(it)
        # 时效窗: 超过 72 小时的旧条目不入选 (冷启动不回填);
        # 注意去重边界: 过期条目不记入 seen.json, 每轮由时效窗过滤即可
        window_hours = config.get("freshness_window_hours",
                                   FRESHNESS_WINDOW_HOURS)
        current, stale = [], 0
        for it in fresh:
            pub = parse_pubdate(it["published"])
            if pub is not None:
                if pub.tzinfo is None:
                    pub = pub.replace(tzinfo=SH_TZ)
                age_h = (run_dt - pub).total_seconds() / 3600
                if age_h > window_hours:
                    stale += 1
                    continue
            current.append(it)
        src_report["new"] = len(fresh)
        src_report["stale_skipped"] = stale
        log_line(f"    去重后新增 {len(fresh)} 条, 其中过期跳过 {stale} 条 "
                 f"(>{window_hours}h), 待筛 {len(current)} 条")
        fresh = current

        # 按源规则筛选
        picked = []
        if src["filter"] == "all_new":
            for it in fresh:
                picked.append((it, "官方源新增, 全收"))
        elif src["filter"] == "ai_keywords":
            for it in fresh:
                hits = hn_match(it)
                if hits:
                    picked.append((it, "AI 相关, 命中: " + "、".join(hits[:4])))
            picked = picked[:src.get("max_items", 3)]
            log_line(f"    HN 筛选: {len(fresh)} 条新增中 {len(picked)} 条"
                     f"命中 AI 关键词 (上限 {src.get('max_items', 3)} 条)")
        elif src["filter"] == "paper_score":
            scored = []
            for it in fresh:
                score, reasons = arxiv_score(it)
                if score >= ARXIV_MIN_SCORE:
                    scored.append((score, it, reasons))
            scored.sort(key=lambda x: -x[0])
            for score, it, reasons in scored[:src.get("max_items", 2)]:
                picked.append((it, f"arXiv 评分 {score}, " + "; ".join(reasons)))
            log_line(f"    arXiv 筛选: {len(fresh)} 条新增中 {len(scored)} 条"
                     f"评分达标 (≥{ARXIV_MIN_SCORE}), 取前 {src.get('max_items', 2)} 条")

        # 先收集各源筛选结果, 跨源合并与配额分配在全轮结束后统一做
        for it, reason in picked:
            picked_all.append({
                "source": sid,
                "source_name": src["name"],
                "kind": src["kind"],
                "title": it["title"],
                "link": it["link"],
                "published": it["published"],
                "summary": it["summary"],
                "reason": reason,
                "full_text_source": "rss",
                "note": ("仅基于 RSS 摘要"
                         if len(it["summary"]) < FULLTEXT_MIN_SUMMARY_CHARS
                         else ""),
                "merged_from": [],
            })
        src_report["picked"] = len(picked)
        archive["sources"][sid] = src_report

    # 跨源同事件去重 (配额分配前合并, 合并后不单独占配额; 官方博客为主源)
    picked_all, merges = merge_same_event(picked_all, config)
    archive["merges"] = merges

    # 配额分配: 按配置顺序填充, 每轮总计 <= 8 条
    for e in picked_all:
        if len(selected) >= total_quota:
            archive["quota_cut_candidates"].append({
                "source": e["source"], "title": e["title"],
                "link": e["link"], "reason": e["reason"],
                "cut": "本轮总配额 8 条已满",
            })
            continue
        selected.append(e)
    for sid in archive["sources"]:
        archive["sources"][sid]["selected"] = sum(
            1 for e in selected if e["source"] == sid)

    # 补抓正文 (后置统一处理): 官方源、摘要过短的入选条目, 按摘要长度升序
    # (空摘要优先), 每轮最多 FULLTEXT_MAX_PER_RUN 篇
    official_ids = {s["id"] for s in config.get("sources", [])
                    if s["kind"] == "official"}
    need = [e for e in selected
            if e["source"] in official_ids
            and len(e["summary"]) < FULLTEXT_MIN_SUMMARY_CHARS]
    need.sort(key=lambda e: len(e["summary"]))
    for e in need[:FULLTEXT_MAX_PER_RUN]:
        log_line(f"  补抓正文: {e['title'][:40]}...")
        body = fetch_fulltext(e["link"], timeout, retries, interval)
        if body:
            e["summary"] = body[:800]
            e["full_text_source"] = "article"
            e["note"] = ""
        else:
            e["note"] = "仅基于 RSS 摘要 (正文补抓失败)"

    archive["selected"] = selected
    archive["duration_seconds"] = round(time.time() - t0, 1)

    # 写盘: 归档 + 状态日志 (不写 seen.json, 见 --mark-seen)
    day_dir = os.path.join(ARCHIVE_DIR, date_str)
    os.makedirs(day_dir, exist_ok=True)
    archive_path = os.path.join(day_dir, f"run-{run_id}.json")
    save_json(archive_path, archive)
    duration = round(time.time() - t0, 1)
    n_ok = sum(1 for s in archive["sources"].values()
               if s["status"] == "ok")
    n_fail = len(archive["sources"]) - n_ok
    status_line = (
        f"[{run_dt.strftime('%Y-%m-%d %H:%M:%S')} CST] run={run_id} "
        f"sources={len(archive['sources'])} ok={n_ok} failed={n_fail} "
        f"selected={len(selected)} duration={duration}s "
        f"archive={archive_path}\n")
    with open(STATUS_LOG, "a", encoding="utf-8") as f:
        f.write(status_line)
    for sid, rep in archive["sources"].items():
        with open(STATUS_LOG, "a", encoding="utf-8") as f:
            f.write(f"  {sid}: {rep['status']} attempts={rep['attempts']} "
                    f"fetched={rep['fetched']} new={rep['new']} "
                    f"stale_skipped={rep.get('stale_skipped', 0)} "
                    f"selected={rep['selected']}"
                    + (f" error={rep['error'][:200]}" if rep["error"] else "")
                    + "\n")

    log_line(f"[完成] 用时 {duration}s, 入选 {len(selected)} 条 "
             f"(配额 {total_quota}), 合并同事件 {len(archive.get('merges', []))} 组, "
             f"归档: {archive_path}")
    log_line(f"  去重索引 (本轮未写, 待 --mark-seen): {len(seen_urls)} 条 URL, "
             f"{len(seen_titles)} 个标题")
    return 0


def mark_seen(archive_file):
    """确认条目已入库后, 按归档文件把入选条目的 URL + 标题记入 seen.json。
    只有这一步写 seen.json; 配额截断的候补、过期条目永远不进。"""
    archive = load_json(archive_file, {})
    selected = archive.get("selected", [])
    seen = load_json(SEEN_FILE, {"urls": {}, "titles": {}})
    seen_urls = seen.get("urls", {})
    seen_titles = seen.get("titles", {})
    now = now_sh().isoformat()
    added = 0
    for e in selected:
        # 入选条目本身 + 被合并进它的同事件来源 (已随卡片入库, 不是候补):
        # 一并记 seen, 否则下轮会把被合并的那条当新内容单独再推一次
        links = [(e["link"], e["title"], e["source"])]
        for m in e.get("merged_from", []):
            links.append((m["link"], m["title"], m["source"]))
        for link, title, sid in links:
            if link in seen_urls:
                continue
            seen_urls[link] = {
                "title": title, "source": sid, "first_seen": now,
            }
            nt = norm_title(title)
            if nt:
                seen_titles[nt] = link
            added += 1
    save_json(SEEN_FILE, {"urls": seen_urls, "titles": seen_titles})
    log_line(f"[mark-seen] {archive_file}: 新增 {added} 条, "
             f"索引共 {len(seen_urls)} 条 URL")
    return 0


def mark_urls(urls_file):
    """确认新闻搜索补漏的条目已入库后, 按 JSON 文件把 URL + 标题记入
    seen.json (与 --mark-seen 同样的去重边界: 只有已入库的才记)。
    文件格式: [{"url": ..., "title": ..., "source": ...}, ...]"""
    entries = load_json(urls_file, [])
    seen = load_json(SEEN_FILE, {"urls": {}, "titles": {}})
    seen_urls = seen.get("urls", {})
    seen_titles = seen.get("titles", {})
    now = now_sh().isoformat()
    added = 0
    for e in entries:
        link = e.get("url", "")
        title = e.get("title", "")
        sid = e.get("source", "news-search")
        if not link or link in seen_urls:
            continue
        seen_urls[link] = {"title": title, "source": sid, "first_seen": now}
        nt = norm_title(title)
        if nt:
            seen_titles[nt] = link
        added += 1
    save_json(SEEN_FILE, {"urls": seen_urls, "titles": seen_titles})
    log_line(f"[mark-urls] {urls_file}: 新增 {added} 条, "
             f"索引共 {len(seen_urls)} 条 URL")
    return 0


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--mark-seen":
        sys.exit(mark_seen(sys.argv[2]))
    if len(sys.argv) >= 3 and sys.argv[1] == "--mark-urls":
        sys.exit(mark_urls(sys.argv[2]))
    sys.exit(main())
