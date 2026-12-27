import time
from collections import Counter
from pathlib import Path

from PIL import Image

import reCBZ
import reCBZ.config as config
from reCBZ.archive import ComicArchive
from reCBZ.util import human_bytes, pct_change, shorten, mylog, map_workers, worker_sigint_CTRL_C

actual_stem = ''
_saved = set() # files created by this process


class AbortedRepackError(IOError):
    """Some files couldn't be converted and are missing from the archive"""


def pprint_fmt_stats(base:tuple, totals:tuple) -> None:
    lines = f'┌─ Disk size ({config.samples_count}' + \
             ' pages) with present settings:\n'
    # justify to the left and right respectively. effectively the same
    # as using f'{part1: <25} | {part2: >8}\n'
    part1 = f'│   {base[1]}'.ljust(37)
    part2 = f'{human_bytes(base[0])}'.rjust(8)
    lines += f'{part1} {part2} |  0.00%\n'
    for i, total in enumerate(totals):
        if i == len(totals)-1:
            prefix = '└─'
        else:
            prefix = '├─'
        change = pct_change(base[0], total[0])
        part1 = f'{prefix}{i+1} {total[1]}'.ljust(37)
        part2 = f'{human_bytes(total[0])}'.rjust(8)
        lines += f'{part1} {part2} | {change}\n'
    mylog('', progress=True)
    print(lines[0:-1]) # strip last newline


def pprint_repack_stats(source:dict, new:dict, start_t:float) -> None:
    end_t = time.perf_counter()
    elapsed = f'{end_t - start_t:.2f}s'
    max_width = config.term_width()
    new_size = new['size']
    source_size = source['size']
    name = new['name']
    op = f"{source['type'].upper()} -> {new['type'].upper()}"
    if len(name) > max_width - 36:
        name = shorten(name, width=max_width - 36)
    if new_size > source_size:
        verb = 'INCREASE!'
    else:
        verb = 'decrease'
    change = pct_change(source_size, new_size)
    line1 = f"┌─ {op}: '{name}' completed in {elapsed}\n"
    line2 = f"└───■■ Source: {human_bytes(source_size)} ■ New: " +\
            f"{human_bytes(new_size)} ■ {change} {verb} ■■"
    length = len(line1) if len(line1) > len(line2) else len(line2)
    splitter = ''.rjust(length, '-')
    lines = line1 + line2 + '\n' + splitter
    mylog('', progress=True)
    if config.loglevel >= 0: print(lines)


def save(book):
    global actual_stem
    bad_files = book.bad_files
    if len(bad_files) > 0:
        if not config.force_write:
            for file in bad_files:
                print(f'[!] damaged page: {book.describe(file)}')
            print(f"[!] {len(bad_files)} files couldn't be converted")
            print('[!] Aborting (--force not specified)')
            raise AbortedRepackError(f"{len(bad_files)} damaged pages")

    # fix suffix when source has two suffixes (kobo epub)
    try:
        actual_stem = reCBZ.KEPUB_EPUB.match(book.fp.name).group(0)
        # suffix = '.kepub.epub'
    except AttributeError:
        actual_stem = book.fp.stem
        # suffix = book.fp.suffix
    if not config.no_write:
        if config.overwrite:
            name = str(Path.joinpath(book.fp.parents[0], actual_stem))
            # the new file may have another extension. don't replace a third,
            # unrelated file just because it happens to share the name
            target = book.output_path(config.archive_format, name)
            if target.exists() and not target.samefile(book.fp):
                raise AbortedRepackError(f"'{target}' already exists")
        # elif savedir TODO
        else:
            base = name = str(Path.joinpath(Path.cwd(), f'{actual_stem} [reCBZ]'))
            # books from different folders may share the same name
            i = 2
            while str(book.output_path(config.archive_format, name)).lower() in _saved:
                name = f'{base} ({i})'
                i += 1
        try:
            new_fp = Path(book.write_archive(config.archive_format, file_name=name))
        except OSError as err:
            raise AbortedRepackError(f"couldn't save, original not modified: {err}") from err
        _saved.add(str(new_fp).lower())
        # only safe to delete once the new archive has been written
        if config.overwrite and book.fp.exists() and not new_fp.samefile(book.fp):
            book.fp.unlink()
    else:
        new_fp = book.fp
    return str(new_fp)


@worker_sigint_CTRL_C
def check_page_worker(fp) -> tuple:
    """Return the format and size of an image, or the reason it can't be read"""
    try:
        with Image.open(fp) as img:
            img.load()
            return True, img.format, img.size
    except Exception as err: # Pillow's parsers raise all sorts of things
        return False, str(err) or type(err).__name__, None


def check_archive(fp:str) -> None:
    """Unpack and read every page. Raises AbortedRepackError if any is damaged"""
    book = ComicArchive(fp)
    try:
        chapters = book.fetch_chapters()
        paths = [page.fp for page in book.fetch_pages()]
        results = map_workers(check_page_worker, paths)
    finally:
        book.cleanup()
    mylog('', progress=True)
    damaged = 0
    for path, (success, detail, _) in zip(paths, results):
        if not success:
            damaged += 1
            print(f'[!] damaged page: {book.describe(path)}: {detail}')
    if damaged > 0:
        raise AbortedRepackError(f'{damaged} damaged pages')
    formats = Counter(detail for _, detail, _ in results)
    size, _ = Counter(size for _, _, size in results).most_common(1)[0]
    if config.loglevel >= 0:
        in_chapters = f' in {len(chapters)} chapters' if len(chapters) > 1 else ''
        print(f"[i] {Path(fp).name}: {len(paths)} pages{in_chapters}, "
              f"{'/'.join(sorted(formats))}, mostly {size[0]}x{size[1]}")


def compare_fmts_archive(fp:str, quiet=False) -> tuple:
    """Run a sample with each image format, return the results"""
    book = ComicArchive(fp)
    try:
        return _compare(book, quiet)
    finally:
        book.cleanup()


def _compare(book, quiet=False) -> tuple:
    results = book.compute_fmt_sizes()
    if not quiet:
        pprint_fmt_stats(results[0], results[1:])
    return results


def _repack(book, start_t:float, source_size:int, fmt=None) -> str:
    source_stats = {'name':book.fp.stem,
                    'size':source_size,
                    'type':book.fp.suffix[1:]}
    book.convert_pages(fmt) # other attributes are inherited from Config at init
    new_fp = Path(save(book))
    new_stats = {'name':new_fp.name,
                 'size':new_fp.stat().st_size,
                 'type':new_fp.suffix[1:]}
    pprint_repack_stats(source_stats, new_stats, start_t)
    return str(new_fp)


def repack_archive(fp:str, choose_fmt=None) -> str:
    """Repack the archive, converting all images within. choose_fmt is an
    optional function which receives the book and returns a format name
    Returns path to repacked archive"""
    if config.loglevel >= 0: print(shorten('[i] Repacking', fp))
    start_t = time.perf_counter()
    book = ComicArchive(fp)
    try:
        fmt = choose_fmt(book) if choose_fmt is not None else None
        return _repack(book, start_t, Path(fp).stat().st_size, fmt)
    finally:
        book.cleanup()


def join_archives(main_path:str, paths:list) -> str:
    """Concatenates the contents of paths to main_path and repacks
    Returns path to concatenated archive"""
    start_t = time.perf_counter()
    all_paths = [main_path, *paths]
    if config.loglevel >= 0:
        print('[i] Joining, in this order:')
        for i, fp in enumerate(all_paths, start=1):
            print(f'{i:>4}. {Path(fp).name}')

    books, problems = [], []
    try:
        # find every problem before spending any time on conversion
        for fp in all_paths:
            book = ComicArchive(fp)
            try:
                book.fetch_pages()
                books.append(book)
            except (OSError, ValueError) as err:
                book.cleanup()
                problems.append(f'{Path(fp).name}: {err}')
        for problem in problems:
            print(f'[!] {problem}')
        # a book which silently lacks a chapter is worse than no book
        if problems and not config.force_write:
            raise AbortedRepackError(f"{len(problems)} files can't be joined. "
                                     "use --force to leave them out")
        if len(books) < 2:
            raise AbortedRepackError('at least two valid files are needed')
        source_size = sum(book.fp.stat().st_size for book in books)
        for book in books[1:]:
            books[0].add_chapter(book)
        return _repack(books[0], start_t, source_size)
    finally:
        for book in books:
            book.cleanup()


def assist_repack_archive(fp:str) -> str:
    """Run a sample with each image format, then ask which to repack
    the rest of the archive with
    Returns path to repacked archive"""
    def ask(book) -> str:
        results = _compare(book)
        options_dic = {i : total[2] for i, total in enumerate(results[1:])}
        metavar = f'[1-{len(options_dic)}]'
        while True:
            try:
                reply = int(input(f"■─■ Proceed with {metavar}: ")) - 1
                return options_dic[reply]
            except (ValueError, KeyError):
                print('[!] Ctrl+C to cancel')
    return repack_archive(fp, ask)


def auto_repack_archive(fp:str) -> str:
    """Run a sample with each image format, then automatically pick
    the smallest format to repack the rest of the archive with
    Returns path to repacked archive"""
    return repack_archive(fp, lambda book: _compare(book, quiet=True)[1][2])
