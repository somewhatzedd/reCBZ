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


# known bugs, not fixed yet. strict, so fixing one without updating this fails

known_bug = pytest.mark.xfail(strict=True)


@known_bug
def test_nodown(recbz, library, cwd):
    recbz('--nodown', '--size', '30x40', make_archive(library / 'book.cbz'))
    assert page_size(cwd / 'book [reCBZ].cbz') == (60, 80)


@known_bug
def test_size_keeps_aspect_ratio(recbz, library, cwd):
    recbz('--size', '30x60', make_archive(library / 'book.cbz'))
    assert page_size(cwd / 'book [reCBZ].cbz') == (30, 40)


@known_bug
def test_epub_page_dimensions(recbz, library, cwd):
    recbz('--epub', make_archive(library / 'book.cbz'))
    with zipfile.ZipFile(cwd / 'book [reCBZ].epub') as archive:
        assert b'height="80"' in archive.read('EPUB/page_1.xhtml')


@known_bug
def test_comicinfo_is_kept(recbz, library, cwd):
    recbz(make_archive(library / 'book.cbz', extra=[('ComicInfo.xml', b'<ComicInfo/>')]))
    with zipfile.ZipFile(cwd / 'book [reCBZ].cbz') as archive:
        assert 'ComicInfo.xml' in archive.namelist()


@known_bug
def test_truncated_page_does_not_crash(recbz, library):
    # flat colors compress so well that Pillow tolerates the missing data
    buffer = io.BytesIO()
    Image.effect_noise((300, 400), 60).save(buffer, 'JPEG')
    data = buffer.getvalue()
    book = make_archive(library / 'book.cbz', extra=[('004.jpg', data[:len(data) // 2])])
    assert recbz(book).returncode == 2


@known_bug
def test_cmyk_to_png(recbz, library):
    book = make_archive(library / 'book.cbz', extra=[('004.jpg', image(mode='CMYK'))])
    assert recbz('-c', 'png', book).returncode == 0


@known_bug
def test_auto_with_few_pages(recbz, library):
    assert recbz('--auto', make_archive(library / 'book.cbz')).returncode == 0


@known_bug
def test_output_encoding(recbz, library):
    assert recbz(make_archive(library / 'book.cbz'), encoding='cp1252').returncode == 0


@known_bug
def test_kobo_nia_profile(recbz, library):
    assert recbz('-p', 'KON', make_archive(library / 'book.cbz')).returncode == 0
