"""Reconstruct two machine-inserted advertising layouts from the immutable text.

These checks do not consume candidate labels, AI verdicts or chapter metadata.
Each result binds a complete physical line to the structure that supports it.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from math import gcd
import re
import unicodedata

from ad_rules import normalize_match_text
from parse_structure import parse_cn_number


@dataclass(frozen=True)
class Mark:
    line: int
    end: int
    method: str
    group: int
    title_span: tuple[int, int] | None = None


_HOST = r"[a-z0-9][a-z0-9-]{1,40}\.(?:com|net|org|cn|cc|top|xyz)"
_DOMAIN = re.compile(rf"(?<![a-z0-9.-]){_HOST}(?![a-z0-9.-])")
_SITE = re.compile(r"[\u3400-\u9fff]{2,6}(?:中文|小说|文学)网")
_NOT_NAME = re.compile(r"[我你他她谁哪]|再见|离开|签名|署名|首发|登陆|登录|欢迎|来自|原载|转自|来源")
_LABEL = re.compile(r"^作者(?:有话要说|有话说|有事说|有情况|大声说|推荐|告诉你|荐|讲|说|(?:\(SITE\))?p[.。]?s)?:?")
_MAIL = re.compile(r",?(?:无法访问|访问不了)(?:小说)?请(?:发邮件至|发送邮件获取最新地址)[a-z0-9_]{1,24}@HOST$")
_PROMO = re.compile(
    r"(?:喜欢小说的朋友,请不要错过:|精品小说都在这连载呢:|发现一个好网站,都在这连载:|"
    r"附:每天更新最新最全的小说:|优秀的在线阅读网站|想看更多TITLE相关小说,请访问:)SITE\(HOST\)"
    r"|喜欢小说的欢迎访问:(?:SITE(?:在浏览器中输入:)?)?HOST"
    r"|(?:最好看|最新最全)的小说尽在SITE:HOST"
    r"|在线阅读全文访问:HOST\(SITE\)"
    r"|免费的阅读网站欢迎[棒捧]场:SITE网址:HOST"
    r"|全本txt下载自SITE\(HOST\)欢迎访问"
    r"|发现一个非常棒的阅读网站:SITE,地址:HOST"
    r"|你想看的小说都在SITE给你下载好啦:HOST"
    r"|爱小说,爱SITE:HOST,十万本小说等着你"
    r"|更多好看的文章:HOST"
    r"|书友们,书荒请去最新最全的小说网站:SITE"
    r"|(?:[\u3400-\u9fffa-z]{0,3}小说,){1,3}耽美小说尽在:SITE"
)
_CITATION = re.compile(
    r"纸条|便签|字条|告示|证物|证据|线索|密码|口令|暗号|遗言|抄录|原文|写着|写道|"
    r"签名|署名|落款|首发|原载|版权|复述|短信|屏幕|聊天记录|招牌|抄下|"
    r"(?:哪|什么).{0,8}(?:网站|平台|连载|发表|书站)|(?:写|打|敲|留下|输入).{0,8}(?:个字|一行)|"
    r"这(?:行字|段话|个网址|个链接|封信)|上(?:面|一行)的(?:字|地址)|网址|链接|域名|印着|"
    r"(?:切勿|不要|禁止|别|不能|并未).{0,12}(?:访问|相信|点击|下载|打开)"
)
_BANNER = re.compile(rf"本书下载自([\u3400-\u9fff]{{2,10}}):(?:www\.)?({_HOST})")
_BACKUP = re.compile(rf"备用(?:地址|域名|网址):(?:www\.)?({_HOST})")
_UPDATE = re.compile(r"《[\u3400-\u9fffa-zA-Z0-9]{2,40}》无错章节将持续在更新[,，]")
_DIVIDER = re.compile(r"[-=]{6,48}")
_CHAPTER = re.compile(r"第([0-9零〇一二两三四五六七八九十百千万]{1,10})章(?:[ \t]+[^。；：:“”]{1,45})?")
_AFTERWORD = re.compile(r"^(?:番外|终章|完结|单章|.{0,4}请假)")
_MIN_REPEATS = 12


def _safe_neighbors(lines: list[str], start: int, stop: int) -> bool:
    previous = next((s.strip() for s in reversed(lines[max(0, start-4):start]) if s.strip()), "")
    following = next((s.strip() for s in lines[stop:stop+5] if s.strip() and not _DIVIDER.fullmatch(s.strip())), "")
    return bool(
        previous and following and "如下" not in previous and not previous.endswith(("：", ":", "“", "「", "『"))
        and not _CITATION.search(previous) and not _CITATION.search(following)
    )


def _book_title(header: str) -> str:
    return normalize_match_text(header.split("作者", 1)[0]).strip("《》")


def _periodic(lines: list[str]) -> dict[int, int]:
    """Distinct full invitations, one destination and a common insertion grid."""
    if len(lines) < _MIN_REPEATS * 20:
        return {}
    groups: dict[int, int] = {}
    positions = []
    hosts: set[str] = set()
    sites: Counter[str] = Counter()
    blocks = []
    # Recover the advertised site name from the exact site(domain) spelling.
    named = re.compile(rf"([\u3400-\u9fff]{{2,6}}(?:小说|中文|文学)网)\(({_HOST})\)")
    for i, line in enumerate(lines):
        if i < 2 or lines[i-1] or not line or len(line) > 128:
            continue
        part = normalize_match_text(line)
        if not any(word in part for word in ("小说", "阅读", "文章", "作者")):
            continue
        stop = i+1
        if not _DOMAIN.search(part) or (stop < len(lines) and lines[stop].startswith(("无法访问", "访问不了"))):
            if stop >= len(lines) or not 1 <= len(lines[stop]) <= 100:
                continue
            part += normalize_match_text(lines[stop])
            stop += 1
        targets = set(_DOMAIN.findall(part))
        if not targets:
            continue
        if len(targets) != 1 or not _safe_neighbors(lines, i, stop):
            return {}
        hosts.update(targets)
        sites.update(name for name, _ in named.findall(part))
        positions.append(i - 1 - len(groups) - len(blocks))
        groups.update(dict.fromkeys(range(i, stop), i))
        blocks.append(part)
    if len(blocks) < _MIN_REPEATS or len(hosts) != 1 or not sites or gcd(*positions) < 20:
        return {}
    host = hosts.pop()
    site = max(sites, key=lambda s: (sites[s], -len(s)))
    count = sites[site]
    if count < 3:
        return {}
    book = _book_title(lines[0])
    templates = set()
    for part in blocks:
        value = part.replace(host, "HOST").replace(site, "SITE")
        if book and 2 <= len(book) <= 40 and "想看更多" in value:
            value = value.replace("想看更多" + book + "相关小说", "想看更多TITLE相关小说")
        value = _MAIL.sub("", _LABEL.sub("", value))
        if not _PROMO.fullmatch(value):
            return {}
        templates.add(value)
    if len(templates) < 2 or _reused(lines, groups, {host, site}):
        return {}
    return groups


def _reused(lines: list[str], groups: dict[int, int], targets: set[str], family: str = "") -> bool:
    rest = "\n".join(line for i, line in enumerate(lines) if i not in groups)
    folded = unicodedata.normalize("NFKC", rest).lower()
    folded = re.sub(r"[\s\u200b-\u200d\u2060\ufeff]+", "", folded)
    folded = re.sub(r"(?<=[a-z0-9])(?:[点點][儿兒]?|[·。]|\[\.\])(?=[a-z0-9])", ".", folded)
    if any(target in folded for target in targets):
        return True
    return bool(family and any(_family(host) == family for host in _DOMAIN.findall(folded)))


def _family(host: str) -> str:
    return re.sub(r"\d+(?=\.)", "", host)


def _footers(lines: list[str]) -> dict[int, int]:
    """A download/backup pair and repeated stamps immediately before chapter rules."""
    if len(lines) < 3 or len(lines[0]) > 100 or len(lines[1]) > 100:
        return {}
    first = _BANNER.fullmatch(normalize_match_text(lines[0]))
    second = _BACKUP.fullmatch(normalize_match_text(lines[1]))
    if not first or not second or first[2] == second[1] or lines[2].strip():
        return {}
    family = _family(first[2])
    if family != _family(second[1]) or len(family.partition(".")[0]) < 4:
        return {}
    groups = {0: 0, 1: 0}
    targets: Counter[str] = Counter()
    headings: set[str] = set()
    chapter_count = 0
    last_number = 0
    for i, line in enumerate(lines):
        mark = line.strip()
        if mark.startswith("第") and _CHAPTER.fullmatch(mark):
            if mark in headings:
                return {}
            headings.add(mark)
        if not 4 <= len(mark) <= 52 or i < 4 or lines[i-1].strip():
            continue
        if not (_SITE.fullmatch(mark) or (_DOMAIN.fullmatch(mark.lower()) and _family(mark.lower()) == family)):
            continue
        stop = i+1
        while stop < min(i+4, len(lines)) and not lines[stop].strip():
            stop += 1
        if stop >= len(lines) or not _DIVIDER.fullmatch(lines[stop].strip()):
            continue
        start = i
        if _SITE.fullmatch(mark) and not lines[i-3].strip() and _UPDATE.fullmatch(lines[i-2].strip()):
            start = i-2
        if _NOT_NAME.search(mark) or not _safe_neighbors(lines, start, stop+1):
            return {}
        heading = next((s.strip() for s in lines[stop+1:stop+4] if s.strip()), "")
        chapter = _CHAPTER.fullmatch(heading)
        if chapter:
            number = parse_cn_number(chapter[1])
            if not number or number < last_number or heading in headings:
                return {}
            chapter_count += 1
            last_number = number
        elif not _AFTERWORD.match(heading):
            return {}
        targets[mark.lower()] += 1
        groups[start] = groups[i] = start
    if (not targets or len(targets) > 2 or min(targets.values()) < _MIN_REPEATS
            or not any(_DOMAIN.fullmatch(target) for target in targets)
            or chapter_count < 0.9 * sum(targets.values())
            or _reused(lines, groups, set(targets) | {first[2], second[1]}, family)):
        return {}
    # An ordinary mention of the supplier stays untouched. Preserve a named
    # platform's header too if the story attributes original work to it.
    if any(first[1] in line and re.search("首发|发表|投稿|连载|署名|版权", line) for line in lines[2:]):
        return {}
    return groups


def detect(source: str) -> dict[int, Mark]:
    """Rebuild evidence once for a set of judgments. Never accept a supplied manifest."""
    if len(source) < 5000 or "\n" not in source or ("小说网" not in source and "本书下载自" not in source
                                                      and "中文网" not in source and "文学网" not in source):
        return {}
    lines = source.split("\n")
    groups = _footers(lines)
    method = "chapter_stamp"
    if not groups:
        groups, method = _periodic(lines), "periodic_promotion"
    if not groups or sum(len(lines[i])+1 for i in groups) * 100 >= len(source):
        return {}
    result = {}
    title = _book_title(lines[0]) if method == "periodic_promotion" else ""
    offset = 0
    for i, line in enumerate(lines):
        if i in groups:
            start = offset + len(line) - len(line.lstrip())
            title_span = None
            if title and "想看更多" in line:
                # Only the verified invitation slot can contain the book's own
                # title. These normalized coordinates never become edit offsets.
                pos = normalize_match_text(line).find(f"想看更多{title}相关小说,请访问:")
                if pos >= 0:
                    left = pos + len("想看更多")
                    title_span = (left, left+len(title))
            result[start] = Mark(i+1, offset + len(line.rstrip()), method, groups[i]+1, title_span)
        offset += len(line)+1
    return result
