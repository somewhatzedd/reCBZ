"""One bad file must not affect the others, and order must be preserved"""
import pytest

import reCBZ.__main__ as main

from conftest import image, image_names, make_archive, shades


def outputs(cwd):
    return sorted(path.name for path in cwd.iterdir())


def test_bad_files_do_not_stop_the_rest(recbz, library, cwd):
    make_archive(library / '1.cbz')
    (library / '2.cbz').write_bytes(b'PK\x03\x04 truncated')
    make_archive(library / '3.cbz', extra=[('004.jpg', b'broken')])
    (library / '4.pdf').write_bytes(b'%PDF-1.7')
    (library / 'cover.jpg').write_bytes(image())
    (library / 'convert.bat').write_bytes(b'@echo off')
    make_archive(library / '5.cbz')
    result = recbz(*sorted(library.iterdir()), library / 'missing.cbz', library)
    assert result.returncode == 2
    assert outputs(cwd) == ['1 [reCBZ].cbz', '5 [reCBZ].cbz']
    summary = result.stdout[result.stdout.index('5 of 7 files were not repacked'):]
    for reason in ('damaged or incomplete zip', '1 damaged pages', 'PDF files',
                   'file not found', 'is a directory'):
        assert reason in summary
    assert 'Traceback' not in result.stderr


def test_same_name_in_different_folders(recbz, library, cwd):
    first = make_archive(library / 'v1' / 'book.cbz', 1)
    second = make_archive(library / 'v2' / 'book.cbz', 2)
    assert recbz(first, second).returncode == 0
    assert len(image_names(cwd / 'book [reCBZ].cbz')) == 1
    assert len(image_names(cwd / 'book [reCBZ] (2).cbz')) == 2


def test_join_refuses_to_leave_out_files(recbz, library, cwd):
    books = [make_archive(library / f'{n}.cbz', 1) for n in 'ac']
    bad = library / 'b.cbz'
    bad.write_bytes(b'not a zip')
    result = recbz('--join', books[0], bad, books[1])
    assert result.returncode == 2
    assert 'b.cbz: not an archive' in result.stdout
    assert outputs(cwd) == []
    assert recbz('--join', '--force', books[0], bad, books[1]).returncode == 0
    assert len(image_names(cwd / 'a [reCBZ].cbz')) == 2


def test_join_names_the_book_with_the_damaged_page(recbz, library):
    good = make_archive(library / 'a.cbz')
    bad = make_archive(library / 'b.cbz', extra=[('004.jpg', b'broken')])
    assert 'b.cbz: 004.jpg' in recbz('--join', good, bad).stdout


def chapters(library):
    for i in 1, 2, 9, 10, 11:
        make_archive(library / f'Ch {i} [x].cbz', 0, [('1.jpg', image(color=i * 20))])


def test_join_wildcard_order(recbz, library, cwd):
    chapters(library)
    # expanded by the program on Windows, and like this by the shell on Unix
    for files in [library / '*[x].cbz'], sorted(library.iterdir()):
        assert recbz('--join', *files).returncode == 0
        output = cwd / 'Ch 1 [x] [reCBZ].cbz'
        assert shades(output) == pytest.approx([20, 40, 180, 200, 220], abs=3)
        output.unlink()


def test_join_keeps_explicit_order(recbz, library, cwd):
    chapters(library)
    recbz('--join', *(library / f'Ch {i} [x].cbz' for i in (9, 2, 10)))
    assert shades(cwd / 'Ch 9 [x] [reCBZ].cbz') == pytest.approx([180, 40, 200], abs=3)


def test_unmatched_wildcard_is_reported(recbz, library):
    result = recbz(library / '*.cbz')
    assert result.returncode == 1
    assert 'file not found' in result.stdout


def test_expand_paths_skips_folders(library):
    (library / 'folder').mkdir()
    book = make_archive(library / 'a.cbz')
    assert main.expand_paths([str(library / '*')]) == [str(book)]
