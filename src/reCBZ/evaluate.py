"""Look for anything wrong with the files before performing any operation.
Only reads the list of contents of each archive, so it's fast even with large
collections. Damaged images can only be found by reading them, see --check"""
import re
import shutil
import tempfile
from collections import defaultdict
from multiprocessing.pool import ThreadPool
from pathlib import Path, PurePosixPath

import reCBZ
import reCBZ.config as config
from reCBZ import sources
from reCBZ.sources import BOOK_EXTS, IMAGE_EXTS, UnsupportedFileError, identify, list_contents
from reCBZ.util import human_bytes

EXPECTED_EXTS = {'zip': ('.zip', '.cbz', '.epub'), 'rar': ('.rar', '.cbr'),
                 '7z': ('.7z', '.cb7'), 'tar': ('.tar', '.cbt')}
# words which say nothing about which book it is
COMMON_WORDS = {'the', 'and', 'of', 'page', 'pages', 'img', 'image', 'images', 'scan',
                'scans', 'cover', 'chapter', 'volume', 'vol', 'digital', 'epub', 'static',
                'comic', 'comics', 'manga', 'book', 'empire', 'recbz', 'oebps', 'part', 'issue'}


class Report():
    def __init__(self, fp):
        self.fp = fp
        self.problem = None # the reason it can't be used, if any
        self.warnings = [] # might be wrong, but doesn't prevent anything
        self.notes = []


def find_gaps(names) -> list:
    """Return the numbers missing from a sequence of numbered names, each with
    the name preceding it. Only considers names which are otherwise the same,
    to avoid false positives"""
    series = defaultdict(dict)
    spreads = []
    for name in names:
        # nothing but a tag may follow, e.g. 'Chapter 12 [group]'
        text = re.sub(r'(\s*[\[(][^\])]*[\])]|\.(rar|zip|cb[rz7t]|k?epub))+$', '', name.casefold())
        # parts and extras such as 10.5 don't belong to the sequence
        match = re.match(r'(.*?)(\d+)\s*$', text)
        if match is None or re.search(r'\d\.$', match[1]):
            continue
        series[match[1]][int(match[2])] = name
        # a file with two pages, like 'page 12-13'
        spread = re.match(r'(.*?)(\d+)\s*[-_&+]\s*$', match[1])
        if spread and 0 < int(match[2]) - int(spread[2]) <= 3:
            spreads.append((spread[1], dict.fromkeys(range(int(spread[2]), int(match[2]) + 1), name)))
    for prefix, numbers in spreads:
        if prefix in series:
            series[prefix].update(numbers)

    gaps = []
    for numbers in series.values():
        missing = sorted(set(range(min(numbers), max(numbers))) - set(numbers))
        # too many of them means these are not consecutive to begin with
        if len(numbers) >= 3 and len(missing) <= len(numbers) / 4:
            gaps.extend((number, numbers.get(number - 1)) for number in missing)
    return sorted(gaps, key=lambda gap: gap[0])


def _words(text) -> set:
    return {w for w in re.findall(r'[^\W\d_]{3,}', text.casefold())} - COMMON_WORDS


def _foreign_title(fp, images):
    """Return the title used inside of the archive, if it has nothing in common
    with the name of the file, or of the folders it's in"""
    folders = {name.parts[0] for name in images if len(name.parts) > 1}
    if len(folders) != 1 or len(images) < 2:
        return None
    title = folders.pop()
    # release details within parentheses, e.g. publisher and scanner
    words = _words(re.sub(r'[\[(][^\])]*[\])]', '', title))
    path = Path(fp).resolve()
    outer = _words(' '.join((path.stem, path.parent.name, path.parent.parent.name)))
    # single words tend to be abbreviations. some names have no words at all
    if len(words) >= 2 and _words(path.stem) and not words & outer:
        return title
    return None


def _list(gaps) -> str:
    text = ', '.join(str(number) for number, _ in gaps[:8])
    return text + (f' and {len(gaps) - 8} more' if len(gaps) > 8 else '')


def _is_spread(fp, name) -> bool:
    """Pages 12 and 13 are often merged into a single wide image named 12"""
    size = sources.image_size(fp, name)
    return size is not None and size[0] > size[1]


def evaluate(fp) -> Report:
    report = Report(fp)
    try:
        kind, offset = identify(fp)
        entries = list_contents(fp, reCBZ.GLOBAL_CACHEDIR)
    except (UnsupportedFileError, OSError) as err:
        report.problem = str(err)
        return report

    entries = [e for e in entries if '__MACOSX' not in e.name.split('/')
               and not PurePosixPath(e.name).name.startswith('._')]
    images = [e for e in entries if e.name.lower().endswith(IMAGE_EXTS)]
    archives = [e for e in entries if e.name.lower().endswith(BOOK_EXTS)]
    unknown = [e for e in entries if '.' not in PurePosixPath(e.name).name]
    needed = sum(e.size or 0 for e in entries)
    empty = [e for e in images if e.size == 0]

    if any(e.encrypted for e in entries):
        report.problem = 'password protected'
    # files without extension may still turn out to be images
    elif not images and not archives and not unknown:
        report.problem = 'no images found'
    elif needed > shutil.disk_usage(tempfile.gettempdir()).free:
        report.problem = f'not enough space to unpack ({human_bytes(needed)} needed)'
    elif empty and not config.force_write:
        report.problem = f'{len(empty)} empty pages'
    if report.problem:
        return report

    if offset > 0:
        report.notes.append(f'{kind} archive hidden inside of another file')
    elif Path(fp).suffix.lower() not in EXPECTED_EXTS[kind]:
        report.notes.append(f'actually a {kind} file')
    if archives:
        report.notes.append(f'contains {len(archives)} archives, which will become chapters')
        gaps = find_gaps(PurePosixPath(e.name).stem for e in archives)
        if gaps:
            report.warnings.append(f'may be missing chapters: {_list(gaps)}')

    paths = [PurePosixPath(e.name) for e in images]
    # pages of different chapters may use the same names
    names = {str(path.with_suffix('')): entry.name for path, entry in zip(paths, images)}
    gaps = [(number, previous) for number, previous in find_gaps(names)
            if previous is None or not _is_spread(fp, names[previous])]
    if gaps:
        report.warnings.append(f'may be missing pages: {_list(gaps)}')
    contents = [(e.size, e.crc) for e in images if e.size and e.crc]
    # epubs commonly include the cover twice
    repeated = len(contents) - len(set(contents))
    if repeated > 1:
        report.warnings.append(f'{repeated} repeated pages')
    title = _foreign_title(fp, paths)
    if title is not None:
        report.warnings.append(f"may be a different book: '{title}'")
    return report


def evaluate_all(paths, notes=False) -> list:
    """Print anything of interest, and return (path, problem) for each file
    which can't be used"""
    reCBZ.GLOBAL_CACHEDIR.mkdir(exist_ok=True)
    if config.loglevel >= 0:
        print(f'[i] Evaluating {len(paths)} files')
    if not paths: return []
    # mostly waits for the disk, or for other programs
    with ThreadPool(min(4, len(paths))) as pool:
        reports = pool.map(evaluate, paths)

    problems = []
    for report in reports:
        name = Path(report.fp).name
        if report.problem:
            print(f'[!] {name}: {report.problem}')
            problems.append((report.fp, report.problem))
        if config.loglevel >= 0:
            for warning in report.warnings:
                print(f'[?] {name}: {warning}')
            if notes:
                for note in report.notes:
                    print(f'[i] {name}: {note}')

    if config.loglevel >= 0:
        folders = defaultdict(list)
        for path in paths:
            folders[Path(path).parent].append(Path(path).name)
        for folder, names in folders.items():
            gaps = find_gaps(names)
            if gaps:
                where = folder.resolve().name
                print(f"[?] '{where}' may be missing files: {_list(gaps)}")
    return problems
