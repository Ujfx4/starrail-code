#!/usr/bin/env python3
"""崩壊：スターレイルの新しい交換コードをDiscord Webhookに投稿する。外部パッケージ不要。

情報源は3つ。毎回全部確認し、先に載った所から投稿する。投稿済みは
seen.json で管理するので、後から他の情報源に載っても二重投稿しない。
- OpenGachaCodes API（api.ennead.cc、英語）
- スタレWiki（Fandom）Redemption Code の有効コード一覧（英語）
- Game8「シリアルコードの一覧」（日本語、報酬の個数あり）
"""
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone

API = "https://api.ennead.cc/codes/starrail"
WIKI = (
    "https://honkai-star-rail.fandom.com/api.php?action=parse"
    "&page=Redemption_Code&prop=wikitext&format=json"
)
GAME8 = "https://game8.jp/houkaistarrail/524795"
WEBHOOK = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
# 別サーバー用（任意）。未設定なら投稿先は1つだけ。
WEBHOOK_2 = os.environ.get("DISCORD_WEBHOOK_URL_2", "").strip()
ROLE_ID = "1582673567945068615"
ROLE_ID_2 = "1582906018642399302"  # 別サーバー側のメンション先。空ならメンションなし
STATE = "seen.json"
REMOTE_SEEN = "https://raw.githubusercontent.com/Ujfx4/starrail-code/main/seen.json"
GIFT = "https://hsr.hoyoverse.com/gift"

CODE_RE = re.compile(r"[A-Za-z0-9]{4,24}")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

SOURCES = {
    "api": ("コードAPI", "https://github.com/torikushiii/OpenGachaCodes"),
    "wiki": ("スタレWiki", "https://honkai-star-rail.fandom.com/wiki/Redemption_Code"),
    "game8": ("Game8", GAME8),
}

# 英語の報酬名を日本語に寄せる
CONTENT_JA = {
    "Stellar Jade": "星玉",
    "Credit": "信用ポイント",
    "Credits": "信用ポイント",
    "Fuel": "燃料",
    "Traveler's Guide": "漫遊指南",
    "Refined Aether": "精製エーテル",
    "Condensed Aether": "濃縮エーテル",
    "Sparse Aether": "希薄エーテル",
    "Lost Gold Fragment": "遺失砕金",
    "Bottled Soda": "缶入りカコカーラ",
    "Aeon Balloon": "星神バルーン",
    "Heroic Variable": "英雄の変数",
    "Adventure Log": "冒険記録",
}


def reward_ja(items):
    """[("Stellar Jade", "60"), ...] → 「星玉60個、...」"""
    items = sorted(items, key=lambda x: CONTENT_JA.get(x[0], x[0]) != "星玉")
    out = []
    for name, num in items:
        ja = CONTENT_JA.get(name, name)
        unit = "" if ja == "信用ポイント" else "個"
        out.append(f"{ja}{num}{unit}" if num else ja)
    return "、".join(out)


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "starrail-code-bot/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def api_candidates():
    out = []
    for item in get_json(API):
        code = (item.get("code") or "").strip()
        if not CODE_RE.fullmatch(code):
            continue
        items = []
        for reward in item.get("rewards", []):
            m = re.fullmatch(r"(.+?) x(\d+)", reward.strip())
            if m and not m.group(1).startswith("Unknown reward"):
                items.append((m.group(1), m.group(2)))
        out.append((code, reward_ja(items), "", [code], "api"))
    return out


def wiki_candidates():
    """スタレWikiの有効コード（<!--active-->〜<!--expired-->）だけ解析する"""
    text = get_json(WIKI)["parse"]["wikitext"]["*"]
    start = text.find("<!--active-->")
    end = text.find("<!--expired-->")
    if start < 0 or end < 0:
        return []
    section = re.sub(r"<!--.*?-->", "", text[start:end], flags=re.S)

    out = []
    for block in section.split("{{Redemption Code Row")[1:]:
        m = re.match(r"\|([^|]+)\|", block)
        if not m:
            continue
        code = m.group(1).strip()
        if not CODE_RE.fullmatch(code):
            continue
        srv = re.search(r"\|([AG]|CN|NA|EU|SEA|SAR)\|", block)
        if srv and srv.group(1) not in ("A", "G"):
            continue  # 中国服専用などは除外
        items = []
        im = re.search(r"\{\{Item List\|([^}]+)\}\}", block)
        if im:
            for part in im.group(1).split(";"):
                part = part.split("|")[0]  # |mode=br を落とす
                mm = re.fullmatch(r"(.+?)\*(\d+)", part.strip())
                if mm:
                    items.append((mm.group(1).strip(), mm.group(2)))
        # 期限は「発見日|期限」の並び。indef等は不明扱い
        valid = ""
        dm = re.search(r"\}\}\|(\d{4}-\d{2}-\d{2})\|([^}|]+)", block)
        if dm and DATE_RE.fullmatch(dm.group(2).strip()):
            valid = dm.group(2).strip()
        out.append((code, reward_ja(items), valid, [code], "wiki"))
    return out


def game8_candidates():
    """Game8のコード一覧表を解析する（報酬は品名×個数、期限は不明扱い）"""
    req = urllib.request.Request(
        GAME8, headers={"User-Agent": "Mozilla/5.0 (starrail-code-bot/1.0)"}
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        html = r.read().decode("utf-8", errors="ignore")

    out = []
    for row in re.findall(r"<tr>(.*?)</tr>", html, flags=re.S):
        m = re.search(r'a-clipboard__textInput" value="([^"]+)"', row)
        if not m:
            continue
        code = m.group(1).strip()
        if not CODE_RE.fullmatch(code):
            continue
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S)
        items = []
        if len(cells) > 1:
            text = re.sub(r"<[^>]+>", " ", cells[1])
            text = re.sub(r"\s+", " ", text)
            for name, num in re.findall(r"・\s*([^・×]+?)\s*×\s*(\d+)", text):
                name = re.sub(r"（[^）]*）", "", name).strip()
                if name:
                    items.append((name, num))
        out.append((code, reward_ja(items), "", [code], "game8"))
    return out


def post(webhook, payload_dict):
    payload = json.dumps(payload_dict).encode("utf-8")
    req = urllib.request.Request(
        webhook,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "starrail-code-bot/1.0"},
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        r.read()


def remote_seen():
    """main の最新 seen.json を取る。

    遅れて同時に始まった定期実行が concurrency で直列化されても、
    後続の実行はトリガー時点の古いコミットを checkout するため、
    手元の seen.json だけ見ると先行実行が投稿済みのコードを
    もう一度投稿してしまう。投稿前に必ず最新の投稿済みと合わせる。
    """
    try:
        subprocess.run(
            ["git", "fetch", "--quiet", "origin", "main"],
            check=True, timeout=30, capture_output=True,
        )
        out = subprocess.run(
            ["git", "show", "origin/main:seen.json"],
            check=True, timeout=30, capture_output=True, text=True,
        ).stdout
        return {str(c).lower() for c in json.loads(out)}
    except Exception:
        pass
    try:
        now = int(datetime.now(timezone.utc).timestamp())
        return {str(c).lower() for c in get_json(f"{REMOTE_SEEN}?t={now}")}
    except Exception as e:
        print(f"remote seen check failed: {e}")
        return set()


def load_seen():
    try:
        with open(STATE, encoding="utf-8") as f:
            seen = {str(c).lower() for c in json.load(f)}
    except FileNotFoundError:
        seen = set()
    return seen | remote_seen()


def save_seen(seen):
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(sorted(seen), f, ensure_ascii=False, indent=0)


def main():
    if not WEBHOOK:
        sys.exit("DISCORD_WEBHOOK_URL is not set")

    seen = load_seen()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # 情報源を統合（同じコードは報酬・期限が分かる方を優先）
    merged = {}
    for source in (api_candidates, wiki_candidates, game8_candidates):
        try:
            candidates = source()
        except Exception as e:  # 片方が落ちてももう片方で続行
            print(f"{source.__name__} failed: {e}")
            continue
        for code, reward, valid, group, src in candidates:
            key = code.lower()
            if key in merged:
                old = merged[key]
                merged[key] = (old[0], old[1] or reward, old[2] or valid, old[3], old[4])
            else:
                merged[key] = (code, reward, valid, group, src)

    fresh = []
    claimed = set(seen)
    for code, reward, valid, group, src in merged.values():
        if valid and valid < today:
            continue  # 期限切れは無視
        keys = {code.lower()} | {c.lower() for c in group}
        if keys & claimed:
            continue  # 投稿済み、または同じコード群の別名
        fresh.append((code, reward, valid, group, src))
        claimed |= keys

    # 情報源の取得中に別の実行が投稿していた場合に備え、投稿直前にも確認
    seen |= remote_seen()
    fresh = [
        item for item in fresh
        if not ({item[0].lower()} | {c.lower() for c in item[3]}) & seen
    ]

    if not fresh:
        print("no new codes")
        return

    # Embed形式: コードが受け取りリンク、報酬は太文字
    lines = []
    for code, reward, valid, group, src in fresh:
        lines.append(f"[`{code}`](<{GIFT}?code={code}>)")
        if reward:
            lines.append(f"**{reward}**")
        if valid:
            y, m, d = valid.split("-")
            lines.append(f"-# 期限：{int(m)}月{int(d)}日まで")
        else:
            lines.append("-# 期限：不明")
    lines.append("")
    lines.append(f"[受け取りページ](<{GIFT}>)")
    used = []
    for *_, src in fresh:
        if src not in used:
            used.append(src)
    src_text = "、".join(f"[{SOURCES[s][0]}](<{SOURCES[s][1]}>)" for s in used)
    now = int(datetime.now(timezone.utc).timestamp())
    lines.append(f"-# 出典：{src_text} ・ <t:{now}:R>に確認")
    embed = {
        "title": "崩壊：スターレイル",
        "description": "\n".join(lines)[:4000],
        "color": 0x5F63B9,
    }
    # 投稿先ごとにメンション先が違う。片方が失敗してももう片方は送り、
    # seen は記録する（失敗側への再送で成功側に二重投稿しないため）。
    destinations = [(WEBHOOK, ROLE_ID)]
    if WEBHOOK_2:
        destinations.append((WEBHOOK_2, ROLE_ID_2))
    posted = 0
    for webhook, role_id in destinations:
        payload = {"embeds": [embed], "allowed_mentions": {"roles": []}}
        if role_id:
            payload["content"] = f"<@&{role_id}>"
            payload["allowed_mentions"] = {"roles": [role_id]}
        try:
            post(webhook, payload)
            posted += 1
        except Exception as e:
            print(f"post failed for one destination: {e}")
    if not posted:
        sys.exit("all Discord posts failed")

    for code, reward, valid, group, src in fresh:
        for c in group:
            seen.add(c.lower())
    seen |= remote_seen()
    save_seen(seen)
    print(f"posted {len(fresh)} codes")


if __name__ == "__main__":
    main()
