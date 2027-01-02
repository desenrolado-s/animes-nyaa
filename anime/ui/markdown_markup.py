"""Convert a safe subset of Markdown (as used in Nyaa descriptions) to Pango markup."""
from __future__ import annotations

import html
import re

_HEADING_RE = re.compile(r'^(#{1,6})\s+(.*)$')
_HR_RE = re.compile(r'^\s*(?:[-*_]\s*){3,}$')
_LIST_RE = re.compile(r'^(\s*)[*+-]\s+(.*)$')
_QUOTE_RE = re.compile(r'^>\s?(.*)$')
_TABLE_SEP_RE = re.compile(r'^\s*\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?\s*$')
_CODE_SPAN_RE = re.compile(r'`([^`\n]+)`')
_IMAGE_RE = re.compile(r'!\[([^\]]*)\]\((https?://[^\s)]+)\)')
_LINK_RE = re.compile(r'\[([^\]]+)\]\((https?://[^\s)]+)\)')
_BARE_URL_RE = re.compile(r'(?<!href=")(?<!">)(https?://[^\s<>)\]]+)')


def _trim_bare_url(url: str) -> tuple[str, str]:
    trimmed = url.rstrip('.,;:!?')
    return trimmed, url[len(trimmed):]
_BOLD_RE = re.compile(r'\*\*([^\n*]+?)\*\*')
_STRIKE_RE = re.compile(r'~~([^\n~]+?)~~')
_ITALIC_RE = re.compile(r'(?<![\w*])\*([^\n*]+?)\*(?![\w*])')
_HEADING_SIZES = {
    1: 'xx-large',
    2: 'x-large',
    3: 'large',
    4: 'medium',
    5: 'medium',
    6: 'small',
}


def _escape(text: str) -> str:
    return html.escape(text, quote=True)


def _format_inline(raw: str) -> str:
    """Format inline Markdown safely using placeholders for code/links."""
    slots: list[str] = []

    def stash(markup: str) -> str:
        token = f'\x00{len(slots)}\x00'
        slots.append(markup)
        return token

    text = _CODE_SPAN_RE.sub(lambda m: stash(f'<tt>{_escape(m.group(1))}</tt>'), raw)
    text = _IMAGE_RE.sub(
        lambda m: stash(
            f'<a href="{_escape(m.group(2))}">🖼 {_escape(m.group(1).strip() or "Imagem")}</a>'
        ),
        text,
    )
    text = _LINK_RE.sub(
        lambda m: stash(f'<a href="{_escape(m.group(2))}">{_escape(m.group(1))}</a>'),
        text,
    )
    def _bare_url(match: re.Match[str]) -> str:
        clean_url, trailing = _trim_bare_url(match.group(1))
        return stash(f'<a href="{_escape(clean_url)}">{_escape(clean_url)}</a>') + trailing

    text = _BARE_URL_RE.sub(_bare_url, text)
    text = _escape(text)
    text = _BOLD_RE.sub(r'<b>\1</b>', text)
    text = _STRIKE_RE.sub(r'<s>\1</s>', text)
    text = _ITALIC_RE.sub(r'<i>\1</i>', text)

    for idx, replacement in enumerate(slots):
        text = text.replace(f'\x00{idx}\x00', replacement)
    return text


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith('|'):
        stripped = stripped[1:]
    if stripped.endswith('|'):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split('|')]


def markdown_to_pango(source: str | None) -> str:
    """Convert Nyaa Markdown description text into valid Pango markup."""
    if not source:
        return ''
    normalized = str(source).replace('\r\n', '\n').replace('\r', '\n').strip()
    if not normalized:
        return ''

    lines = normalized.split('\n')
    out: list[str] = []
    in_code_block = False
    code_lines: list[str] = []
    idx = 0

    while idx < len(lines):
        line = lines[idx]
        if line.strip().startswith('```'):
            if in_code_block:
                out.append(f'<tt>{_escape(chr(10).join(code_lines))}</tt>')
                code_lines = []
                in_code_block = False
            else:
                in_code_block = True
            idx += 1
            continue

        if in_code_block:
            code_lines.append(line)
            idx += 1
            continue

        if _TABLE_SEP_RE.match(line):
            idx += 1
            continue

        if '|' in line and idx + 1 < len(lines) and _TABLE_SEP_RE.match(lines[idx + 1]):
            table_rows = [_split_table_row(line)]
            idx += 2
            while idx < len(lines) and '|' in lines[idx] and lines[idx].strip():
                table_rows.append(_split_table_row(lines[idx]))
                idx += 1
            col_count = max(len(r) for r in table_rows)
            widths = [
                max((len(r[c]) if c < len(r) else 0) for r in table_rows)
                for c in range(col_count)
            ]
            for r_i, row in enumerate(table_rows):
                cells = [
                    (row[c] if c < len(row) else '').ljust(widths[c])
                    for c in range(col_count)
                ]
                rendered = '  │  '.join(_format_inline(cell) for cell in cells).rstrip()
                if r_i == 0:
                    out.append(f'<tt><b>{rendered}</b></tt>')
                else:
                    out.append(f'<tt>{rendered}</tt>')
            continue

        if _HR_RE.match(line):
            out.append('<span alpha="40%">────────────────────────</span>')
            idx += 1
            continue

        heading = _HEADING_RE.match(line)
        if heading:
            level = len(heading.group(1))
            size = _HEADING_SIZES.get(level, 'medium')
            out.append(f'<span weight="bold" size="{size}">{_format_inline(heading.group(2).strip())}</span>')
            idx += 1
            continue

        quote = _QUOTE_RE.match(line)
        if quote:
            out.append(f'<span alpha="78%">│ {_format_inline(quote.group(1))}</span>')
            idx += 1
            continue

        bullet = _LIST_RE.match(line)
        if bullet:
            indent = '  ' * min(len(bullet.group(1)) // 2, 4)
            out.append(f'{indent}• {_format_inline(bullet.group(2))}')
            idx += 1
            continue

        out.append(_format_inline(line))
        idx += 1

    if in_code_block and code_lines:
        out.append(f'<tt>{_escape(chr(10).join(code_lines))}</tt>')

    # Collapse runs of 3+ empty lines down to a single blank line.
    cleaned: list[str] = []
    blank_run = 0
    for entry in out:
        if not entry.strip():
            blank_run += 1
            if blank_run <= 1:
                cleaned.append('')
        else:
            blank_run = 0
            cleaned.append(entry)
    return '\n'.join(cleaned).strip()
