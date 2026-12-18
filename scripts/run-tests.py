#!/usr/bin/env python3
"""Readable unittest runner with clean titles, aligned badges, and GitHub step summary."""

from __future__ import annotations

import argparse
import os
import sys
import time
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

MODULE_LABELS = {
    'test_blueprints': 'Blueprints',
    'test_downloads': 'Downloads & Torrent Bridge',
    'test_mcp_subtitles_and_playback': 'MCP Subtitles & Playback',
    'test_mcp_transport': 'MCP Transport & Bridge',
    'test_media_probe_and_subtitles': 'Media Probe & Subtitles',
    'test_myanimelist': 'MyAnimeList',
    'test_persistence_and_playback': 'Persistence & Playback',
    'test_search_and_metadata': 'Search & Metadata',
    'test_ui_batches': 'UI Batches',
    'test_ui_episode_options': 'UI Episode Options',
    'test_ui_mal': 'UI MyAnimeList',
    'test_ui_overview': 'UI Overview & Catalog',
    'test_ui_playback': 'UI Playback',
    'test_ui_shortcuts': 'UI Shortcuts & My List',
}

WORD_OVERRIDES = {
    'ui': 'UI',
    'css': 'CSS',
    'xml': 'XML',
    'gtk': 'GTK',
    'mal': 'MAL',
    'oauth': 'OAuth',
    'pkce': 'PKCE',
    'patch': 'PATCH',
    'url': 'URL',
    'mpv': 'mpv',
    'mcp': 'MCP',
    'nyaa': 'Nyaa',
    'lastfm': 'Last.fm',
    'myanimelist': 'MyAnimeList',
    'id': 'ID',
    'io': 'IO',
    'ci': 'CI',
}


@dataclass(frozen=True)
class TestRecord:
    module: str
    suite: str
    name: str
    status: str  # 'passed' | 'skipped' | 'failed' | 'error' | 'xfail' | 'xpass'
    duration_ms: float
    detail: str = ''


class Palette:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def wrap(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f'\033[{code}m{text}\033[0m'

    def bold(self, text: str) -> str:
        return self.wrap('1', text)

    def dim(self, text: str) -> str:
        return self.wrap('2', text)

    def green(self, text: str) -> str:
        return self.wrap('32', text)

    def bold_green(self, text: str) -> str:
        return self.wrap('1;32', text)

    def yellow(self, text: str) -> str:
        return self.wrap('33', text)

    def red(self, text: str) -> str:
        return self.wrap('31', text)

    def bold_red(self, text: str) -> str:
        return self.wrap('1;31', text)

    def cyan(self, text: str) -> str:
        return self.wrap('1;36', text)


def _should_use_color(force_color: bool | None, stream: TextIO) -> bool:
    if force_color is not None:
        return force_color
    if os.environ.get('NO_COLOR'):
        return False
    if os.environ.get('FORCE_COLOR') or os.environ.get('GITHUB_ACTIONS') == 'true':
        return True
    return hasattr(stream, 'isatty') and stream.isatty()


def _format_duration(duration_ms: float) -> str:
    if duration_ms >= 1000.0:
        return f'{duration_ms / 1000.0:.2f}s'
    if duration_ms >= 10.0:
        return f'{duration_ms:.0f}ms'
    return f'{duration_ms:.1f}ms'


def _module_label(module: str) -> str:
    if module in MODULE_LABELS:
        return MODULE_LABELS[module]
    stem = module[5:] if module.startswith('test_') else module
    parts = [WORD_OVERRIDES.get(p, p.capitalize()) for p in stem.split('_')]
    return ' '.join(parts)


def _pretty_test_name(name: str) -> str:
    stem = name[5:] if name.startswith('test_') else name
    words = [WORD_OVERRIDES.get(w, w) for w in stem.split('_') if w]
    if not words:
        return name
    first = words[0]
    if first == first.lower():
        words[0] = first.capitalize()
    return ' '.join(words)


def _test_identity(test: unittest.TestCase) -> tuple[str, str, str]:
    module = test.__class__.__module__.split('.')[-1]
    suite = test.__class__.__name__
    name = getattr(test, '_testMethodName', str(test))
    return module, suite, name


class CollectorResult(unittest.TestResult):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[TestRecord] = []
        self._test_started_at: float = 0.0

    def startTest(self, test: unittest.TestCase) -> None:
        super().startTest(test)
        self._test_started_at = time.perf_counter()

    def _elapsed_ms(self) -> float:
        return (time.perf_counter() - self._test_started_at) * 1000.0

    def _record(self, test: unittest.TestCase, status: str, detail: str = '') -> None:
        module, suite, name = _test_identity(test)
        self.records.append(TestRecord(module, suite, name, status, self._elapsed_ms(), detail))

    def addSuccess(self, test: unittest.TestCase) -> None:
        super().addSuccess(test)
        self._record(test, 'passed')

    def addSkip(self, test: unittest.TestCase, reason: str) -> None:
        super().addSkip(test, reason)
        self._record(test, 'skipped', reason)

    def addFailure(self, test: unittest.TestCase, err) -> None:
        super().addFailure(test, err)
        self._record(test, 'failed')

    def addError(self, test: unittest.TestCase, err) -> None:
        super().addError(test, err)
        self._record(test, 'error')

    def addExpectedFailure(self, test: unittest.TestCase, err) -> None:
        super().addExpectedFailure(test, err)
        self._record(test, 'xfail')

    def addUnexpectedSuccess(self, test: unittest.TestCase) -> None:
        super().addUnexpectedSuccess(test)
        self._record(test, 'xpass')


def _group_by_module(records: list[TestRecord]) -> dict[str, list[TestRecord]]:
    grouped: dict[str, list[TestRecord]] = {}
    for rec in records:
        grouped.setdefault(rec.module, []).append(rec)
    return grouped


def _render_tests(
    result: CollectorResult,
    stream: TextIO,
    palette: Palette,
    *,
    show_header: bool,
    show_skip_reasons: bool,
) -> None:
    grouped = _group_by_module(result.records)
    titles = {rec: _pretty_test_name(rec.name) for rec in result.records}
    col_width = max((len(t) for t in titles.values()), default=40)

    if show_header:
        stream.write(f'{palette.bold("Python Tests")}\n')

    for idx, (mod, items) in enumerate(grouped.items()):
        if idx > 0 or show_header:
            stream.write('\n')
        stream.write(f'{palette.cyan(_module_label(mod))}\n')

        for rec in items:
            padded = titles[rec].ljust(col_width)
            timing = _format_duration(rec.duration_ms).rjust(6)

            if rec.status in ('passed', 'xfail'):
                stream.write(f'  {padded}  {palette.green("✓")}  {palette.dim(timing)}\n')
            elif rec.status == 'skipped':
                if show_skip_reasons and rec.detail:
                    reason = palette.dim(rec.detail)
                    stream.write(f'  {palette.dim(padded)}  {palette.yellow("⊘")}  {reason}\n')
                else:
                    stream.write(f'  {palette.dim(padded)}  {palette.yellow("⊘")}\n')
            else:
                name_err = palette.bold_red(padded)
                stream.write(f'  {name_err}  {palette.red("✗")}  {palette.dim(timing)}\n')


def _render_failures(result: CollectorResult, stream: TextIO, palette: Palette) -> None:
    problems: list[tuple[str, unittest.TestCase, str]] = []
    for test, tb in result.failures:
        problems.append(('FAIL', test, tb))
    for test, tb in result.errors:
        problems.append(('ERROR', test, tb))
    if not problems:
        return

    divider = palette.dim('─' * 68)
    stream.write(f'\n{divider}\n{palette.bold_red("Failures")}\n')
    for label, test, tb in problems:
        module, suite, name = _test_identity(test)
        title = _pretty_test_name(name)
        mod_lbl = _module_label(module)
        tag = palette.bold_red(f'[{label}]')
        stream.write(f'\n  {tag} {palette.bold(f"{mod_lbl} › {title}")}\n')
        stream.write(f'  {palette.dim(f"{module}.py :: {suite}.{name}")}\n\n')
        for line in tb.rstrip().splitlines():
            stream.write(f'    {line}\n')


def _render_footer(
    result: CollectorResult,
    elapsed_s: float,
    stream: TextIO,
    palette: Palette,
) -> None:
    passed = sum(1 for r in result.records if r.status in ('passed', 'xfail'))
    skipped = len(result.skipped)
    failed = len(result.failures) + len(result.errors) + len(result.unexpectedSuccesses)

    divider = palette.dim('─' * 68)
    badge = palette.bold_green('✓') if result.wasSuccessful() else palette.bold_red('✗')
    parts = [palette.green(f'{passed} passed')]
    if skipped:
        parts.append(palette.yellow(f'{skipped} skipped'))
    if failed:
        parts.append(palette.red(f'{failed} failed'))
    sep = palette.dim(' · ')
    stream.write(
        f'\n{divider}\n{badge} {sep.join(parts)}  {palette.dim(f"({elapsed_s:.2f}s)")}\n'
    )


def _write_github_step_summary(
    result: CollectorResult,
    elapsed_s: float,
    summary_path: Path,
) -> None:
    grouped = _group_by_module(result.records)
    icon = '✅' if result.wasSuccessful() else '❌'
    lines = [
        f'### {icon} Python Unit Tests',
        '',
        '| Suite | Passed | Skipped | Failed | Duration |',
        '| :--- | :---: | :---: | :---: | ---: |',
    ]
    total_passed = total_skipped = total_failed = 0
    for mod, items in grouped.items():
        p = sum(1 for r in items if r.status in ('passed', 'xfail'))
        s = sum(1 for r in items if r.status == 'skipped')
        f = sum(1 for r in items if r.status in ('failed', 'error', 'xpass'))
        dur = _format_duration(sum(r.duration_ms for r in items))
        total_passed += p
        total_skipped += s
        total_failed += f
        lines.append(f'| {_module_label(mod)} | {p} | {s} | {f} | {dur} |')

    total_row = (
        f'| **Total** | **{total_passed}** | **{total_skipped}** '
        f'| **{total_failed}** | **{elapsed_s:.2f}s** |'
    )
    lines.extend([total_row, ''])

    with summary_path.open('a', encoding='utf-8') as handle:
        handle.write('\n'.join(lines))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Run Python unittest suite with clean output.')
    parser.add_argument(
        '-s', '--start-dir', default='tests', help='Directory to discover tests in.'
    )
    parser.add_argument('-p', '--pattern', default='test*.py', help='Filename pattern for tests.')
    parser.add_argument('-k', dest='name_patterns', action='append', help='Substring test filter.')
    parser.add_argument(
        '-v', '--verbose', action='store_true', help='Include skip reasons next to skipped tests.'
    )
    parser.add_argument(
        '--embedded',
        action='store_true',
        help='Omit outer header and summary footer (for use inside scripts/check.sh).',
    )
    color_group = parser.add_mutually_exclusive_group()
    color_group.add_argument('--color', dest='force_color', action='store_true', default=None)
    color_group.add_argument('--no-color', dest='force_color', action='store_false', default=None)
    parser.add_argument(
        '--summary-file',
        default=os.environ.get('GITHUB_STEP_SUMMARY', ''),
        help='Optional Markdown file to append a summary table to.',
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    repo_root = str(Path(__file__).resolve().parent.parent)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)

    args = parse_args(argv)
    stream = sys.stdout
    palette = Palette(_should_use_color(args.force_color, stream))

    loader = unittest.TestLoader()
    if args.name_patterns:
        loader.testNamePatterns = [p if '*' in p else f'*{p}*' for p in args.name_patterns]
    suite = loader.discover(start_dir=args.start_dir, pattern=args.pattern)

    started_at = time.perf_counter()
    result = CollectorResult()
    suite.run(result)
    elapsed_s = time.perf_counter() - started_at

    show_chrome = not args.embedded
    _render_tests(
        result,
        stream,
        palette,
        show_header=show_chrome,
        show_skip_reasons=args.verbose,
    )
    _render_failures(result, stream, palette)
    if show_chrome:
        _render_footer(result, elapsed_s, stream, palette)
    stream.flush()

    if args.summary_file:
        _write_github_step_summary(result, elapsed_s, Path(args.summary_file))

    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
