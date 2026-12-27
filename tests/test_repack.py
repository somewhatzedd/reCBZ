import io
import zipfile

import pytest
from PIL import Image

from conftest import image, image_names, make_archive, page_size, shades


def test_keeps_original_and_page_order(recbz, library, cwd):
    book = make_archive(library / 'book.cbz', 12)
    before = book.read_bytes()
    assert recbz(book).returncode == 0
    assert book.read_bytes() == before
    result = shades(cwd / 'book [reCBZ].cbz')
    assert len(result) == 12
    assert result == sorted(result)


@pytest.mark.parametrize('pages', [1, 4])
def test_sequential_has_only_converted_pages(recbz, library, cwd, pages):
    assert recbz('--sequential', '-c', 'png', make_archive(library / 'book.cbz', pages)).returncode == 0
    names = image_names(cwd / 'book [reCBZ].cbz')
    assert names == [f'{i:03}.png' for i in range(1, pages + 1)]


@pytest.mark.parametrize('fmt', ['jpeg', 'png', 'webp'])
@pytest.mark.parametrize('options', [['--sequential'], ['--process', 3]])
def test_same_name_pages_are_all_kept(recbz, library, cwd, fmt, options):
    book = make_archive(library / 'book.cbz', 0, extra=[
        ('001.jpeg', image(color=10)),
        ('001.jpg', image(color=60)),
        ('001.png', image('PNG', color=110)),
        ('001_2.png', image('PNG', color=160)),
        ('002.jpg', image(color=210))])
    result = recbz(*options, '-c', fmt, book)
    assert result.returncode == 0, result.stderr
    output = cwd / 'book [reCBZ].cbz'
    assert len(set(image_names(output))) == 5
    assert sorted(shades(output)) == pytest.approx([10, 60, 110, 160, 210], abs=3)


@pytest.mark.parametrize('output_format', ['cbz', 'epub'])
def test_join_epubs(recbz, library, cwd, output_format):
    """Discarded epub files used to shift pages into the wrong chapter"""
    for name, pages in ('a', 3), ('b', 4):
        assert recbz('--epub', make_archive(library / f'{name}.cbz', pages)).returncode == 0
    result = recbz('--join', f'--{output_format}', cwd / 'a [reCBZ].epub', cwd / 'b [reCBZ].epub')
    assert result.returncode == 0, result.stderr
    names = image_names(cwd / f'a [reCBZ] [reCBZ].{output_format}')
    assert len(names) == len(set(names)) == 7
    if output_format == 'cbz':
        assert sum(name.startswith('v1/') for name in names) == 3
        assert sum(name.startswith('v2/') for name in names) == 4


def test_nodown(recbz, library, cwd):
    recbz('--nodown', '--size', '30x40', make_archive(library / 'book.cbz'))
    assert page_size(cwd / 'book [reCBZ].cbz') == (60, 80)


def test_size_keeps_aspect_ratio(recbz, library, cwd):
    recbz('--size', '30x60', make_archive(library / 'book.cbz'))
    assert page_size(cwd / 'book [reCBZ].cbz') == (30, 40)


def test_noup(recbz, library, cwd):
    recbz('--noup', '--size', '600x800', make_archive(library / 'book.cbz'))
    assert page_size(cwd / 'book [reCBZ].cbz') == (60, 80)


@pytest.mark.parametrize('size, expected', [((60, 80), (30, 40)), ((80, 60), (40, 30))])
def test_landscape_pages_rotate_screen(recbz, library, cwd, size, expected):
    recbz('--size', '30x40', make_archive(library / 'book.cbz', 0, [('1.jpg', image(size=size))]))
    assert page_size(cwd / 'book [reCBZ].cbz') == expected


def test_epub_page_dimensions(recbz, library, cwd):
    recbz('--epub', make_archive(library / 'book.cbz'))
    with zipfile.ZipFile(cwd / 'book [reCBZ].epub') as archive:
        assert b'height="80"' in archive.read('EPUB/page_1.xhtml')


def test_comicinfo_is_kept(recbz, library, cwd):
    recbz(make_archive(library / 'book.cbz', extra=[('ComicInfo.xml', b'<ComicInfo/>')]))
    with zipfile.ZipFile(cwd / 'book [reCBZ].cbz') as archive:
        assert 'ComicInfo.xml' in archive.namelist()


def test_truncated_page_does_not_crash(recbz, library):
    # flat colors compress so well that Pillow tolerates the missing data
    buffer = io.BytesIO()
    Image.effect_noise((300, 400), 60).save(buffer, 'JPEG')
    data = buffer.getvalue()
    book = make_archive(library / 'book.cbz', extra=[('004.jpg', data[:len(data) // 2])])
    assert recbz(book).returncode == 2


def test_cmyk_to_png(recbz, library):
    book = make_archive(library / 'book.cbz', extra=[('004.jpg', image(mode='CMYK'))])
    assert recbz('-c', 'png', book).returncode == 0


@pytest.mark.parametrize('pages', [1, 3, 12])
def test_auto(recbz, library, cwd, pages):
    result = recbz('--auto', '--process', 2, make_archive(library / 'book.cbz', pages))
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(image_names(cwd / 'book [reCBZ].cbz')) == pages


@pytest.mark.parametrize('options', [[], ['--epub'], ['--auto'], ['--version']])
def test_no_temporary_files_left(recbz, library, tmp_path, options):
    recbz(*options, '--process', 2, make_archive(library / 'book.cbz'))
    assert [p for p in (tmp_path / 'temp').iterdir() if p.name.startswith('reCBZ')] == []


def test_join_drops_comicinfo_and_counts_all_sources(recbz, library, cwd):
    extra = [('ComicInfo.xml', b'<ComicInfo/>')]
    books = [make_archive(library / f'{n}.cbz', 2, extra) for n in 'ab']
    result = recbz('--join', *books)
    with zipfile.ZipFile(cwd / 'a [reCBZ].cbz') as archive:
        assert 'ComicInfo.xml' not in archive.namelist()
    size = sum(book.stat().st_size for book in books) / 1024
    assert f'Source: {size:.2f}KB' in result.stdout


def test_output_encoding(recbz, library):
    assert recbz(make_archive(library / 'book.cbz'), encoding='cp1252').returncode == 0


def test_kobo_nia_profile(recbz, library):
    assert recbz('-p', 'KON', make_archive(library / 'book.cbz')).returncode == 0
