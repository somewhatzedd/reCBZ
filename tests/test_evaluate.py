import zipfile

import pytest

import reCBZ
from reCBZ import evaluate, sources

from conftest import image, image_names, make_archive, shades
from test_sources import make_7z


@pytest.fixture(autouse=True)
def cachedir(monkeypatch, tmp_path):
    path = tmp_path / 'cache'
    path.mkdir()
    monkeypatch.setattr(reCBZ, 'GLOBAL_CACHEDIR', path)


def pages(*names, **kwargs):
    return [(name, image(color=i * 20, **kwargs)) for i, name in enumerate(names, start=1)]


@pytest.mark.parametrize('names, expected', [
    (['p1', 'p2', 'p3', 'p5'], [4]),
    (['p1', 'p2', 'p3'], []),
    (['Ch 1 [x]', 'Ch 2 (2012) [x]', 'Ch 3', 'Ch 4.rar [x].kepub.epub', 'Ch 6.cbz'], [5]),
    (['Ch 1', 'Ch 2', 'Ch 2.5', 'Ch 3'], []),
    (['p 1', 'p 2', 'p 3-4', 'p 5'], []), # double page
    (['Issue 26 - 1', 'Issue 26 - 2', 'Issue 26 - 3', 'Issue 26 - 27', 'Issue 26 - 28'], []),
    (['a 1', 'a 2', 'a 3', 'a 4', 'b 6', 'b 7', 'b 8', 'b 9'], []),
    (['2019', '2150', '2388'], []),
    ([], [])])
def test_find_gaps(names, expected):
    assert [number for number, _ in evaluate.find_gaps(names)] == expected


def test_nothing_to_report(library):
    report = evaluate.evaluate(make_archive(library / 'book.cbz', 10))
    assert (report.problem, report.warnings, report.notes) == (None, [], [])


@pytest.mark.parametrize('size, is_missing', [((60, 80), True), ((120, 80), False)])
@pytest.mark.parametrize('kind', ['zip', '7z'])
def test_missing_page_unless_previous_is_a_spread(monkeypatch, tmp_path, library, kind, size, is_missing):
    files = [(f'd/{i}.jpg', image(color=i * 20, size=size if i == 3 else (60, 80)))
             for i in (1, 2, 3, 5, 6)]
    book = make_archive(library / 'book.cbz', 0, files)
    if kind == '7z':
        import test_sources
        monkeypatch.setattr(test_sources, 'make_archive', lambda *args: book)
        book = make_7z(tmp_path, library / 'book.7z')
    assert evaluate.evaluate(book).warnings == (['may be missing pages: 4'] if is_missing else [])


def test_repeated_pages(library):
    book = make_archive(library / 'book.cbz', 5, [(f'{i:03}.jpg', image(color=20)) for i in (6, 7)])
    assert evaluate.evaluate(book).warnings == ['2 repeated pages']


@pytest.mark.parametrize('filename, warns', [
    ('Crossed - Psychopath 04', True), ('Fear Agent 26', False), ('04', False)])
def test_different_title(library, filename, warns):
    names = [f'Fear Agent 026 (2009) (Digital)/{i}.jpg' for i in range(1, 4)]
    report = evaluate.evaluate(make_archive(library / f'{filename}.cbz', 0, pages(*names)))
    assert any('different book' in warning for warning in report.warnings) == warns


def test_encrypted_zip(library):
    book = make_archive(library / 'book.cbz')
    data = bytearray(book.read_bytes())
    for signature, offset in (b'PK\x03\x04', 6), (b'PK\x01\x02', 8):
        start = 0
        while (start := data.find(signature, start)) != -1:
            data[start + offset] |= 1
            start += 4
    book.write_bytes(data)
    assert evaluate.evaluate(book).problem == 'password protected'


def test_not_enough_space(monkeypatch, library):
    usage = type('Usage', (), {'free': 10})
    monkeypatch.setattr(evaluate.shutil, 'disk_usage', lambda path: usage)
    assert 'not enough space' in evaluate.evaluate(make_archive(library / 'book.cbz')).problem


def test_not_a_comic(library):
    book = make_archive(library / 'book.zip', 0, [('readme.txt', b'hello')])
    assert evaluate.evaluate(book).problem == 'no images found'


def test_list_matches_between_programs(tmp_path, library, monkeypatch):
    """The fallbacks know less about each file, but must find the same ones"""
    book = make_7z(tmp_path, library / 'book.7z')
    expected = ['001.jpg', '002.jpg', '003.jpg']
    assert [e.name for e in sources.list_contents(book, tmp_path)] == expected
    programs = list(sources._list_commands(book))
    monkeypatch.setattr(sources, '_list_commands', lambda fp: programs[-1:])
    if sources.shutil.which(programs[-1][0]):
        assert [e.name for e in sources.list_contents(book, tmp_path)] == expected


def test_problems_are_found_before_any_changes(recbz, library, cwd):
    good = make_archive(library / 'a.cbz')
    empty = make_archive(library / 'b.cbz', extra=[('004.jpg', b'')])
    result = recbz('-O', good, empty)
    assert result.returncode == 2
    assert result.stdout.index('b.cbz: 1 empty pages') < result.stdout.index('Repacking')


def test_missing_chapter_is_reported(recbz, library):
    for i in 1, 2, 3, 5:
        make_archive(library / f'Chapter {i}.cbz')
    result = recbz('--join', library / '*.cbz')
    assert result.returncode == 0
    assert "'library' may be missing files: 4" in result.stdout


def test_check_writes_nothing(recbz, library, cwd, tmp_path):
    good = make_archive(library / 'a.cbz')
    bad = make_archive(library / 'b.cbz', extra=[('004.jpg', b'broken')])
    before = bad.read_bytes()
    result = recbz('--check', '-O', good)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'a.cbz: 3 pages, JPEG, mostly 60x80' in result.stdout
    result = recbz('--check', '-O', good, bad)
    assert result.returncode == 2
    assert 'damaged page: b.cbz: 004.jpg' in result.stdout
    assert '1 of 2 files have problems' in result.stdout
    assert bad.read_bytes() == before
    assert list(cwd.iterdir()) == []
    assert not [p for p in (tmp_path / 'temp').iterdir() if p.name.startswith('reCBZ')]


# archives inside of archives

def nested(tmp_path, *chapters):
    """Each chapter is a tuple of page shades"""
    result = []
    for name, colors in chapters:
        inner = make_archive(tmp_path / 'inner' / name, 0,
                             [(f'{i}.jpg', image(color=c)) for i, c in enumerate(colors)])
        result.append((name, inner.read_bytes()))
    return result


@pytest.mark.parametrize('output_format', ['cbz', 'epub'])
def test_nested_archives_become_chapters(recbz, tmp_path, library, cwd, output_format):
    book = make_archive(library / 'vol.zip', 0, [
        ('cover.jpg', image(color=10)),
        *nested(tmp_path, ('Ch 10.cbz', (150, 180)), ('Ch 2.cbz', (90, 120)), ('Ch 1.cbz', (30, 60)))])
    result = recbz(f'--{output_format}', book)
    assert result.returncode == 0, result.stdout + result.stderr
    output = cwd / f'vol [reCBZ].{output_format}'
    assert shades(output) == pytest.approx([10, 30, 60, 90, 120, 150, 180], abs=3)
    if output_format == 'cbz':
        assert [name[:2] for name in image_names(output)] == ['v1', 'v2', 'v2', 'v3', 'v3', 'v4', 'v4']


def test_join_keeps_nested_chapters(recbz, tmp_path, library, cwd):
    first = make_archive(library / 'a.zip', 0, nested(tmp_path, ('1.cbz', (20,)), ('2.cbz', (60,))))
    second = make_archive(library / 'b.zip', 0, nested(tmp_path, ('3.cbz', (100,)), ('4.cbz', (140,))))
    assert recbz('--join', first, second).returncode == 0
    output = cwd / 'a [reCBZ].cbz'
    assert shades(output) == pytest.approx([20, 60, 100, 140], abs=3)
    assert [name[:2] for name in image_names(output)] == ['v1', 'v2', 'v3', 'v4']


def test_damaged_nested_archive_keeps_original(recbz, tmp_path, library):
    book = make_archive(library / 'vol.zip', 0, [
        *nested(tmp_path, ('1.cbz', (20,))), ('2.cbz', b'PK\x03\x04 truncated')])
    before = book.read_bytes()
    result = recbz('-O', book)
    assert result.returncode == 2
    assert '2.cbz: damaged or incomplete zip' in result.stdout
    assert book.read_bytes() == before


def test_unrelated_nested_archive_is_left_out(recbz, tmp_path, library, cwd):
    extras = make_archive(tmp_path / 'extras.zip', 0, [('readme.txt', b'hello')]).read_bytes()
    result = recbz(make_archive(library / 'book.cbz', 2, [('extras.zip', extras)]))
    assert result.returncode == 0
    assert 'leaving out extras.zip' in result.stdout
    assert image_names(cwd / 'book [reCBZ].cbz') == ['001.jpeg', '002.jpeg']


def test_nesting_has_a_limit(recbz, tmp_path, library):
    data = make_archive(tmp_path / '0.zip', 1).read_bytes()
    for i in range(1, 6):
        data = make_archive(tmp_path / f'{i}.zip', 0, [('inner.zip', data)]).read_bytes()
    book = library / 'book.zip'
    book.write_bytes(data)
    result = recbz(book)
    assert result.returncode == 2
    assert 'too many archives' in result.stdout
