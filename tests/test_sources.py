import io
import shutil
import tarfile
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from reCBZ import sources
from reCBZ.util import human_sort

from conftest import image, image_names, make_archive, shades


def make_7z(tmp_path, dest, pages=3):
    """There's no free program that writes .rar, but both use the same code"""
    folder = tmp_path / 'to_compress'
    with zipfile.ZipFile(make_archive(tmp_path / 'temp.zip', pages)) as archive:
        archive.extractall(folder)
    import subprocess
    commands = list(sources._external_commands('x', tmp_path))
    for name, _ in commands:
        program = shutil.which(name)
        if program and '7z' in Path(name).name:
            subprocess.run([program, 'a', '-t7z', str(dest), str(folder / '*')], check=True, capture_output=True)
            return dest
    pytest.skip('7-Zip is not installed')


@pytest.mark.parametrize('expected', [
    ['Chapter 1.cbz', 'Chapter 2.cbz', 'Chapter 10.cbz', 'Chapter 10.5.cbz', 'Chapter 11.cbz'],
    ['Ch 9 [reCBZ].kepub.epub', 'Ch 10 [reCBZ].kepub.epub', 'Ch 10.5 [reCBZ].kepub.epub'],
    ['Ch 10.kepub.epub', 'Ch 10.5.kepub.epub'],
    ['page2.jpg', 'Page3.jpg', 'page10.jpg'],
    ['Vol 1/9.jpg', 'Vol 1 extra/1.jpg', 'Vol 2/1.jpg']])
def test_human_sort(expected):
    assert human_sort(reversed(expected)) == expected


def test_7z_and_wrong_extension(recbz, tmp_path, library, cwd):
    book = make_7z(tmp_path, library / 'book.7z').rename(library / 'book.cbz')
    result = recbz(book)
    assert result.returncode == 0, result.stdout
    assert shades(cwd / 'book [reCBZ].cbz') == pytest.approx([20, 40, 60], abs=3)


def test_archive_appended_to_image(recbz, tmp_path, library, cwd):
    book = library / 'book.zip'
    book.write_bytes(image() + make_7z(tmp_path, tmp_path / 'inner.7z').read_bytes())
    assert recbz(book).returncode == 0
    assert len(image_names(cwd / 'book [reCBZ].cbz')) == 3


def test_overwrite_7z(recbz, tmp_path, library):
    book = make_7z(tmp_path, library / 'book.cb7')
    assert recbz('-O', book).returncode == 0
    assert [p.name for p in library.iterdir()] == ['book.cbz']


def test_missing_7zip_is_explained(monkeypatch, tmp_path):
    monkeypatch.setattr(sources.shutil, 'which', lambda name: None)
    book = tmp_path / 'book.cbr'
    book.write_bytes(b'Rar!\x1a\x07' + b'x' * 50)
    with pytest.raises(sources.UnsupportedFileError, match='install 7-Zip'):
        sources.unpack(book, tmp_path)


def test_tar_stays_inside_destination(tmp_path):
    book = tmp_path / 'book.cbt'
    with tarfile.open(book, 'w') as archive:
        for name in '1.jpg', '../escaped.jpg':
            info = tarfile.TarInfo(name)
            info.size = len(image())
            archive.addfile(info, io.BytesIO(image()))
        link = tarfile.TarInfo('2.jpg')
        link.type, link.linkname = tarfile.SYMTYPE, '/etc/passwd'
        archive.addfile(link)
    dest = tmp_path / 'dest'
    dest.mkdir()
    sources.unpack(book, dest)
    assert [p.name for p in dest.iterdir()] == ['1.jpg']
    assert not (tmp_path / 'escaped.jpg').exists()


@pytest.mark.parametrize('data, reason', [
    (b'%PDF-1.7 ...', 'PDF files are not supported'),
    (b'PK\x03\x04 truncated', 'damaged or incomplete zip'),
    (b'Rar!\x1a\x07\x00 garbage', 'damaged or incomplete rar|install 7-Zip'),
    (b'hello', 'not an archive'),
    (b'', 'not an archive')])
def test_unreadable_files_have_a_reason(tmp_path, data, reason):
    book = tmp_path / 'book.cbz'
    book.write_bytes(data)
    dest = tmp_path / 'dest'
    dest.mkdir()
    with pytest.raises(sources.UnsupportedFileError, match=reason):
        sources.unpack(book, dest)


def test_archive_of_archives(tmp_path):
    inner = make_archive(tmp_path / 'inner.cbz').read_bytes()
    book = make_archive(tmp_path / 'book.zip', 0, [('Chapter 1.cbz', inner)])
    dest = tmp_path / 'dest'
    dest.mkdir()
    sources.unpack(book, dest)
    with pytest.raises(sources.UnsupportedFileError, match='contains other archives'):
        sources.find_pages(dest)


def test_names_differing_only_by_case(tmp_path):
    book = make_archive(tmp_path / 'book.zip', 0, [
        ('1.jpg', image(color=10)), ('1.JPG', image(color=200))])
    dest = tmp_path / 'dest'
    dest.mkdir()
    sources.unpack(book, dest)
    assert len(sources.find_pages(dest)[0]) == 2


def test_junk_is_ignored_and_other_image_types_converted(recbz, library, cwd):
    book = make_archive(library / 'book.cbz', 1, [
        ('__MACOSX/._001.jpg', b'metadata'), ('._001.jpg', b'metadata'),
        ('Thumbs.db', b'junk'), ('release.nfo', b'text'),
        ('002.gif', image('GIF', color=100)), ('003.bmp', image('BMP', color=150)),
        ('004.tif', image('TIFF', color=200))])
    result = recbz(book)
    assert result.returncode == 0, result.stdout
    assert shades(cwd / 'book [reCBZ].cbz') == pytest.approx([20, 100, 150, 200], abs=3)


def test_transparency_becomes_white(recbz, library, cwd):
    buffer = io.BytesIO()
    Image.new('RGBA', (60, 80), (0, 0, 0, 0)).save(buffer, 'PNG')
    recbz('-c', 'jpeg', make_archive(library / 'book.cbz', 0, [('1.png', buffer.getvalue())]))
    assert shades(cwd / 'book [reCBZ].cbz') == [255]


def test_epub_uses_reading_order(recbz, library, cwd):
    """Names are in the opposite order to the one in which pages are displayed"""
    files = [('META-INF/container.xml', b'<container><rootfiles><rootfile full-path="O/b.opf"/></rootfiles></container>'),
             ('O/b.opf', b'''<package xmlns="http://www.idpf.org/2007/opf"><manifest>
                <item id="c" href="i/z.jpg" properties="cover-image"/>
                <item id="p1" href="t/1.xhtml"/><item id="p2" href="t/2.xhtml"/></manifest>
                <spine><itemref idref="p2"/><itemref idref="p1"/></spine></package>'''),
             ('O/t/1.xhtml', b'<img src="../i/a%20a.jpg"/>'),
             ('O/t/2.xhtml', b'<svg><image xlink:href="../i/b.jpg"/></svg>'),
             ('O/i/a a.jpg', image(color=150)), ('O/i/b.jpg', image(color=100)),
             ('O/i/unused.jpg', image(color=200)), ('O/i/z.jpg', image(color=50))]
    result = recbz(make_archive(library / 'book.epub', 0, files))
    assert result.returncode == 0, result.stdout
    output = cwd / 'book [reCBZ].cbz'
    assert shades(output) == pytest.approx([50, 100, 150, 200], abs=3)
    # readers sort by name, so the names must have the same order
    assert image_names(output) == [f'{i:03}.jpeg' for i in range(1, 5)]
