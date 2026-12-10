#!/usr/bin/env python3
"""Pretty unittest runner with grouped output, ANSI colors, and GitHub step summary."""

from __future__ import annotations

import argparse
import os
import sys
import time
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO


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
    return f'{duration_ms:.1f}ms'


def _test_identity(test: unittest.TestCase) -> tuple[str, str, str]:
    module = test.__class__.__module__.split('.')[-1]
    suite = test.__class__.__name__
    name = getattr(test, '_testMethodName', str(test))
    return module, suite, name


class PrettyTestResult(unittest.TestResult):
    def __init__(self, stream: TextIO, palette: Palette) -> None:
        super().__init__()
        self.stream = stream
        self.palette = palette
        self.records: list[TestRecord] = []
        self._current_group: tuple[str, str] | None = None
        self._test_started_at: float = 0.0

    def startTest(self, test: unittest.TestCase) -> None:
        super().startTest(test)
        self._test_started_at = time.perf_counter()

    def _elapsed_ms(self) -> float:
        return (time.perf_counter() - self._test_started_at) * 1000.0

    def _emit_group_if_needed(self, module: str, suite: str) -> None:
        group = (module, suite)
        if group == self._current_group:
            return
        if self._current_group is not None:
            self.stream.write('\n')
        mod_label = self.palette.cyan(f'{module}.py')
        sep = self.palette.dim('›')
        header = f'{mod_label} {sep} {self.palette.bold(suite)}'
        self.stream.write(f'{header}\n')
        self._current_group = group

    def _record(self, test: unittest.TestCase, status: str, detail: str = '') -> None:
        duration_ms = self._elapsed_ms()
        module, suite, name = _test_identity(test)
        self._emit_group_if_needed(module, suite)
        self.records.append(TestRecord(module, suite, name, status, duration_ms, detail))

        timing = self.palette.dim(f'({_format_duration(duration_ms)})')
        if status == 'passed':
            icon = self.palette.green('✓')
            line = f'  {icon} {name} {timing}'
        elif status == 'skipped':
            icon = self.palette.yellow('⊘')
            reason = f' {self.palette.dim("—")} {self.palette.yellow(detail)}' if detail else ''
            line = f'  {icon} {self.palette.dim(name)} {timing}{reason}'
        elif status == 'xfail':
            icon = self.palette.yellow('✓')
            line = f'  {icon} {name} {timing} {self.palette.yellow("(expected failure)")}'
        elif status == 'xpass':
            icon = self.palette.red('✗')
            xpass_note = self.palette.red('(unexpected success)')
            line = f'  {icon} {self.palette.red(name)} {timing} {xpass_note}'
        else:
            icon = self.palette.red('✗')
            label = 'ERROR' if status == 'error' else 'FAIL'
            tag = self.palette.red(f'[{label}]')
            line = f'  {icon} {self.palette.bold_red(name)} {timing} {tag}'

        self.stream.write(f'{line}\n')
        self.stream.flush()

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


def _write_failure_details(result: PrettyTestResult, stream: TextIO, palette: Palette) -> None:
    problems: list[tuple[str, unittest.TestCase, str]] = []
    for test, tb in result.failures:
        problems.append(('FAIL', test, tb))
    for test, tb in result.errors:
        problems.append(('ERROR', test, tb))
    if not problems:
        return

    divider = palette.dim('─' * 72)
    stream.write(f'\n{divider}\n{palette.bold_red("FAILURES & ERRORS")}\n{divider}\n')
    for label, test, tb in problems:
        module, suite, name = _test_identity(test)
        tag = palette.bold_red(f'[{label}]')
        full_name = palette.bold(f'{module}.{suite}.{name}')
        stream.write(f'\n{tag} {full_name}\n')
        stream.write(tb.rstrip() + '\n')


def _write_summary(
    result: PrettyTestResult,
    elapsed_s: float,
    stream: TextIO,
    palette: Palette,
) -> None:
    passed = sum(1 for r in result.records if r.status in ('passed', 'xfail'))
    skipped = len(result.skipped)
    failed = len(result.failures) + len(result.unexpectedSuccesses)
    errors = len(result.errors)
    total = result.testsRun

    divider = palette.dim('─' * 72)
    status_badge = (
        palette.bold_green('PASS') if result.wasSuccessful() else palette.bold_red('FAIL')
    )
    parts = [
        palette.green(f'{passed} passed'),
        palette.yellow(f'{skipped} skipped') if skipped else palette.dim('0 skipped'),
        palette.red(f'{failed} failed') if failed else palette.dim('0 failed'),
        palette.red(f'{errors} errors') if errors else palette.dim('0 errors'),
    ]
    sep = palette.dim(' · ')
    meta = palette.dim(f'({total} total in {elapsed_s:.2f}s)')
    stream.write(f'\n{divider}\n{status_badge}  {sep.join(parts)}  {meta}\n')
    stream.flush()


def _write_github_step_summary(
    result: PrettyTestResult,
    elapsed_s: float,
    summary_path: Path,
) -> None:
    by_module: dict[str, dict[str, float]] = {}
    for rec in result.records:
        bucket = by_module.setdefault(
            f'{rec.module}.py',
            {'passed': 0, 'skipped': 0, 'failed': 0, 'duration_ms': 0.0},
        )
        if rec.status in ('passed', 'xfail'):
            bucket['passed'] += 1
        elif rec.status == 'skipped':
            bucket['skipped'] += 1
        else:
            bucket['failed'] += 1
        bucket['duration_ms'] += rec.duration_ms

    icon = '✅' if result.wasSuccessful() else '❌'
    lines = [
        f'### {icon} Python Unit Tests',
        '',
        '| Module | Passed | Skipped | Failed | Duration |',
        '| :--- | :---: | :---: | :---: | ---: |',
    ]
    total_passed = total_skipped = total_failed = 0
    for mod, stats in by_module.items():
        p = int(stats['passed'])
        s = int(stats['skipped'])
        f = int(stats['failed'])
        total_passed += p
        total_skipped += s
        total_failed += f
        lines.append(
            f'| `{mod}` | {p} | {s} | {f} | {_format_duration(stats["duration_ms"])} |'
        )
    total_row = (
        f'| **Total** | **{total_passed}** | **{total_skipped}** '
        f'| **{total_failed}** | **{elapsed_s:.2f}s** |'
    )
    lines.append(total_row)
    lines.append('')

    with summary_path.open('a', encoding='utf-8') as handle:
        handle.write('\n'.join(lines))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Run Python unittest suite with formatted output.')
    parser.add_argument(
        '-s', '--start-dir', default='tests', help='Directory to discover tests in.'
    )
    parser.add_argument('-p', '--pattern', default='test*.py', help='Filename pattern for tests.')
    parser.add_argument('-k', dest='name_patterns', action='append', help='Substring test filter.')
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
        loader.testNamePatterns = [
            p if '*' in p else f'*{p}*' for p in args.name_patterns
        ]
    suite = loader.discover(start_dir=args.start_dir, pattern=args.pattern)

    stream.write(f'{palette.bold("Python Test Suite")} {palette.dim(f"({args.start_dir})")}\n\n')
    started_at = time.perf_counter()
    result = PrettyTestResult(stream, palette)
    suite.run(result)
    elapsed_s = time.perf_counter() - started_at

    _write_failure_details(result, stream, palette)
    _write_summary(result, elapsed_s, stream, palette)

    if args.summary_file:
        _write_github_step_summary(result, elapsed_s, Path(args.summary_file))

    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
