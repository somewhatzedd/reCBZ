"""Recognize, unpack, and order the contents of the files we're given.
File types are detected by content, since extensions are often wrong"""
import os
import re
import shutil
import subprocess
import tarfile
import zlib
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from typing import NamedTuple, Optional
from urllib.parse import unquote
from uuid import uuid4
from xml.etree import ElementTree
from zipfile import ZipFile, BadZipFile, is_zipfile

from PIL import Image

from reCBZ.util import human_sort, mylog

BOOK_EXTS = ('.cbz', '.zip', '.epub', '.cbr', '.rar', '.cb7', '.7z', '.cbt', '.tar',
             '.pdf', '.mobi', '.azw3')
IMAGE_EXTS = ('.jpg', '.jpeg', '.jpe', '.jfif', '.png', '.webp', '.gif', '.bmp',
              '.tif', '.tiff', '.avif', '.heic', '.heif', '.jp2', '.jxl')
SIGNATURES = {b'Rar!\x1a\x07': 'rar', b"7z\xbc\xaf'\x1c": '7z'}
# how far to look for an archive appended to another file, usually an image
SEARCH_LENGTH = 1024 * 1024


class UnsupportedFileError(ValueError):
    """The file is damaged, or isn't something we can read"""


class NoImagesError(UnsupportedFileError):
    """The file can be read, but isn't a comic"""


class Entry(NamedTuple):
    """A file inside of an archive. Unknown attributes are None"""
    name: str
    size: Optional[int] = None
    crc: Optional[int] = None
    encrypted: bool = False


def identify(fp) -> tuple:
    """Return the type of archive, and the offset at which it starts.
    The type is None if it's not an archive"""
    with open(fp, 'rb') as file:
        head = file.read(SEARCH_LENGTH)
    for signature, kind in SIGNATURES.items():
        if head.startswith(signature):
            return kind, 0
    if is_zipfile(fp):
        return 'zip', 0
    if head.startswith(b'%PDF'):
        return 'pdf', 0
    if head[60:68] == b'BOOKMOBI':
        return 'mobi', 0
    if head[257:262] == b'ustar':
        return 'tar', 0
    if head.startswith(b'PK\x03\x04'):
        return 'damaged zip', 0
    for signature, kind in SIGNATURES.items():
        if signature in head:
            return kind, head.index(signature)
    return None, 0


def looks_like_book(fp) -> bool:
    """False for files which were never meant to be a book, e.g. a stray
    cover.jpg matched by a wildcard"""
    if Path(fp).suffix.lower() in BOOK_EXTS:
        return True
    return Path(fp).suffix.lower() not in IMAGE_EXTS and identify(fp)[0] is not None


def _identify_supported(fp) -> tuple:
    kind, offset = identify(fp)
    if kind is None:
        raise UnsupportedFileError('not an archive')
    elif kind == 'damaged zip':
        raise UnsupportedFileError('damaged or incomplete zip file')
    elif kind in ('pdf', 'mobi'):
        raise UnsupportedFileError(f'{kind.upper()} files are not supported')
    return kind, offset


@contextmanager
def _without_prefix(fp, offset, copy):
    """Path to the archive itself, if it was appended to some other file"""
    if offset == 0:
        yield fp
        return
    mylog(f'{fp}: archive found at byte {offset}')
    try:
        with open(fp, 'rb') as source, open(copy, 'wb') as file:
            source.seek(offset)
            shutil.copyfileobj(source, file)
        yield copy
    finally:
        copy.unlink(missing_ok=True)


def list_contents(fp, tempdir) -> list:
    """Return an Entry for each file, without unpacking them. Raises
    UnsupportedFileError in the same cases as unpack, if noticeable this early"""
    kind, offset = _identify_supported(fp)
    if kind == 'zip':
        try:
            with ZipFile(fp) as archive:
                return [Entry(i.filename, i.file_size, i.CRC, bool(i.flag_bits & 1))
                        for i in archive.infolist() if not i.is_dir()]
        except BadZipFile as err:
            raise UnsupportedFileError(f'damaged zip file ({err})') from err
    elif kind == 'tar':
        try:
            with tarfile.open(fp) as archive:
                return [Entry(member.name, member.size) for member in archive if member.isfile()]
        except (tarfile.TarError, EOFError) as err:
            raise UnsupportedFileError(f'damaged tar file ({err})') from err
    copy = Path(tempdir) / f'{uuid4().hex}.{kind}'
    with _without_prefix(fp, offset, copy) as archive_fp:
        output = _run_external(archive_fp, kind, _list_commands(archive_fp))
    if '\nPath = ' not in f'\n{output}':
        return [Entry(line.strip()) for line in output.splitlines()
                if line.strip() and not line.strip().endswith('/')]
    # 7-Zip separates files with an empty line
    entries = []
    for block in output.replace('\r\n', '\n').split('\n\n'):
        info = dict(line.split(' = ', 1) for line in block.splitlines() if ' = ' in line)
        if 'Path' not in info or info.get('Folder') == '+' or info.get('Attributes', '').startswith('D'):
            continue
        entries.append(Entry(info['Path'].replace('\\', '/'),
                             int(info['Size']) if info.get('Size', '').isdigit() else None,
                             int(info['CRC'], 16) if info.get('CRC') else None,
                             info.get('Encrypted') == '+'))
    return entries


def image_size(fp, name):
    """Dimensions of an image inside of an archive, or None if they can't be
    read without unpacking everything"""
    kind, offset = identify(fp)
    try:
        if kind == 'zip':
            with ZipFile(fp) as archive, archive.open(name) as file, Image.open(file) as img:
                return img.size
        # -so: print the contents. -spd: don't treat the name as a wildcard
        args = ['e', '-so', '-spd', '-y', '-pnone', '--', str(Path(fp).resolve()), name.replace('/', os.sep)]
        for program, arguments in _external_programs(args, None, None):
            program = shutil.which(program)
            if program is not None and arguments is args and kind in ('rar', '7z') and offset == 0:
                result = subprocess.run([program, *args], stdin=subprocess.DEVNULL, capture_output=True)
                with Image.open(BytesIO(result.stdout)) as img:
                    return img.size
    except Exception as err: # Pillow's parsers raise all sorts of things
        mylog(f"{fp}: can't read the size of {name}: {err!r}")
    return None


def unpack(fp, dest) -> None:
    """Extract to dest, or raise UnsupportedFileError with a readable reason"""
    kind, offset = _identify_supported(fp)
    if kind == 'zip':
        _unpack_zip(fp, dest)
    elif kind == 'tar':
        _unpack_tar(fp, dest)
    else:
        with _without_prefix(fp, offset, Path(f'{dest}.{kind}')) as archive_fp:
            _run_external(archive_fp, kind, _unpack_commands(archive_fp, dest), dest)


def _unpack_zip(fp, dest) -> None:
    seen = {}
    try:
        with ZipFile(fp) as archive:
            for info in archive.infolist():
                if info.is_dir(): continue
                # zips can repeat names, and Windows ignores case
                name = info.filename
                previous = seen.setdefault(name.lower(), info.CRC)
                if previous != info.CRC:
                    path, i = Path(name), 2
                    while info.filename.lower() in seen:
                        info.filename = path.with_name(f'{path.stem}_{i}{path.suffix}').as_posix()
                        i += 1
                    seen[info.filename.lower()] = info.CRC
                archive.extract(info, dest)
    except RuntimeError as err: # includes NotImplementedError
        if 'password' in str(err) or 'encrypted' in str(err):
            raise UnsupportedFileError('password protected') from err
        raise UnsupportedFileError(str(err)) from err
    except (BadZipFile, zlib.error, EOFError) as err:
        raise UnsupportedFileError(f'damaged zip file ({err})') from err


def _unpack_tar(fp, dest) -> None:
    try:
        with tarfile.open(fp) as archive:
            for member in archive:
                # only plain files, never links. drop anything outside of dest
                path = Path(dest, member.name).resolve()
                if not member.isfile() or not path.is_relative_to(Path(dest).resolve()):
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                with open(path, 'wb') as file:
                    shutil.copyfileobj(archive.extractfile(member), file)
    except (tarfile.TarError, EOFError) as err:
        raise UnsupportedFileError(f'damaged tar file ({err})') from err


def _external_programs(sevenzip, unrar, libarchive):
    """Programs able to read rar and 7z, best first, with the arguments for
    each. None of them are bundled with us"""
    folders = [os.environ.get(var) for var in ('ProgramFiles', 'ProgramFiles(x86)')]
    known_paths = [str(Path(folder, '7-Zip', '7z.exe')) for folder in folders if folder]
    for name in ('7z', '7zz', *known_paths):
        yield name, sevenzip
    yield 'unrar', unrar
    # libarchive. comes with Windows and MacOS, but GNU tar can't read these
    windows_tar = str(Path(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'tar.exe'))
    for name in ('bsdtar', windows_tar):
        yield name, libarchive


# an (incorrect) password keeps them from asking for one

def _unpack_commands(fp, dest):
    fp, dest = str(Path(fp).resolve()), str(dest)
    return _external_programs(['x', '-y', '-pnone', f'-o{dest}', '--', fp],
                              ['x', '-y', '-pnone', '--', fp, dest + os.sep],
                              ['-xf', fp, '-C', dest])


def _list_commands(fp):
    fp = str(Path(fp).resolve())
    return _external_programs(['l', '-slt', '-ba', '-sccUTF-8', '-pnone', '--', fp],
                              ['lb', '-pnone', '--', fp],
                              ['-tf', fp])


def _run_external(fp, kind, commands, dest=None) -> str:
    """Try each program until one succeeds, and return its output"""
    reason = ''
    found = False
    for name, args in commands:
        program = shutil.which(name)
        if program is None or (kind == '7z' and name == 'unrar'):
            continue
        found = True
        result = subprocess.run([program, *args], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True,
                                encoding='utf-8', errors='replace')
        mylog(f'{program}: returned {result.returncode}')
        if result.returncode == 0:
            return result.stdout
        # the first program is the most reliable, so prefer its opinion
        if not reason:
            output = result.stderr + result.stdout
            if 'password' in output.lower():
                reason = 'password protected'
            else:
                reason = f'damaged or incomplete {kind} file'
        for leftover in Path(dest).iterdir() if dest is not None else ():
            shutil.rmtree(leftover) if leftover.is_dir() else leftover.unlink()
    if not found:
        raise UnsupportedFileError(f'install 7-Zip to read {kind} files')
    raise UnsupportedFileError(reason)


def is_image(fp) -> bool:
    """True if the file is, or at least claims to be, an image. Damaged images
    count, so that missing pages never go unnoticed"""
    if fp.suffix.lower() in IMAGE_EXTS:
        return True
    try:
        with Image.open(fp):
            return True
    except Exception: # Pillow's parsers raise all sorts of things
        return False


def find_pages(root) -> tuple:
    """Return the images in reading order, followed by any archives, and then
    by all remaining files"""
    root = Path(root)
    pages, others = [], []
    for path in root.rglob('*'):
        if path.is_symlink() or not path.is_file():
            continue
        # MacOS metadata, which has the same extension as the actual image
        if '__MACOSX' in path.relative_to(root).parts or path.name.startswith('._'):
            continue
        (pages if is_image(path) else others).append(path)
    archives = [path for path in others if path.suffix.lower() in BOOK_EXTS
                and identify(path)[0] not in (None, 'pdf', 'mobi')]
    if not pages and not archives:
        raise NoImagesError('no images found')
    others = [path for path in others if path not in archives]
    pages = human_sort(pages)
    if (root / 'META-INF' / 'container.xml').is_file():
        pages = _epub_order(root, pages)
    return pages, human_sort(archives), human_sort(others)


def _epub_order(root, pages) -> list:
    """Sort by the order in which the book displays each image. Those it
    doesn't display are placed at the end, except for the cover"""
    by_path = {path.resolve(): path for path in pages}
    order = []

    def add(parent, href, first=False):
        path = by_path.get((parent / unquote(href.split('#')[0])).resolve())
        if path is not None and path not in order:
            order.insert(0 if first else len(order), path)

    def local(element):
        return element.tag.rsplit('}', 1)[-1]

    try:
        container = ElementTree.parse(root / 'META-INF' / 'container.xml')
        opf_name = next(e.get('full-path') for e in container.iter() if local(e) == 'rootfile')
        opf_path = root / unquote(opf_name)
        elements = list(ElementTree.parse(opf_path).iter())
        manifest = {e.get('id'): e for e in elements if local(e) == 'item'}
        for itemref in (e for e in elements if local(e) == 'itemref'):
            item = manifest.get(itemref.get('idref'))
            if item is None: continue
            document = opf_path.parent / unquote(item.get('href', ''))
            if not document.is_file(): continue
            text = document.read_text(encoding='utf-8', errors='replace')
            for href in re.findall(r'''(?:src|href)\s*=\s*["']([^"']+)["']''', text):
                add(document.parent, href)
        if not order:
            return pages
        cover_ids = [e.get('content') for e in elements
                     if local(e) == 'meta' and e.get('name') == 'cover']
        for item_id, item in manifest.items():
            if item_id in cover_ids or 'cover-image' in item.get('properties', '').split():
                add(opf_path.parent, item.get('href', ''), first=True)
    except (ElementTree.ParseError, OSError, StopIteration, TypeError) as err:
        mylog(f"can't read epub page order, sorting by name instead: {err!r}")
        return pages
    return order + [path for path in pages if path not in order]
