"""--overwrite must never lose the original without a good replacement"""
import zipfile

import pytest

import reCBZ.archive
import reCBZ.config as config
from reCBZ import wrappers

from conftest import image, image_names, make_archive


def names(directory):
    return sorted(path.name for path in directory.iterdir())


@pytest.mark.parametrize('pages', [1, 4])
@pytest.mark.parametrize('options', [[], ['--sequential'], ['--process', 2]])
def test_same_format(recbz, library, cwd, pages, options):
    book = make_archive(library / 'book.cbz', pages)
    result = recbz('-O', *options, book)
    assert result.returncode == 0, result.stderr
    assert names(library) == ['book.cbz']
    assert names(cwd) == []
    assert len(image_names(book)) == pages
    with zipfile.ZipFile(book) as archive:
        assert archive.comment == config.ZIPCOMMENT.encode()


@pytest.mark.parametrize('pages', [1, 4])
@pytest.mark.parametrize('options, expected', [
    (['--epub'], 'book.epub'),
    (['-p', 'KOC'], 'book.kepub.epub'),
    (['--zip'], 'book.zip')])
def test_new_format_replaces_original_in_place(recbz, library, cwd, pages, options, expected):
    book = make_archive(library / 'book.cbz', pages)
    result = recbz('-O', *options, book)
    assert result.returncode == 0, result.stderr
    assert names(library) == [expected]
    assert names(cwd) == []
    assert len(image_names(library / expected)) >= pages


def test_unrelated_file_is_not_replaced(recbz, library):
    book = make_archive(library / 'book.cbz')
    other = library / 'book.zip'
    other.write_bytes(b'something else')
    before = book.read_bytes()
    assert recbz('-O', '--zip', book).returncode == 2
    assert other.read_bytes() == b'something else'
    assert book.read_bytes() == before


def test_join_only_replaces_first(recbz, library):
    first = make_archive(library / 'a.cbz', 1)
    second = make_archive(library / 'b.cbz', 3)
    before = second.read_bytes()
    result = recbz('-O', '--join', '--epub', first, second)
    assert result.returncode == 0, result.stderr
    assert names(library) == ['a.epub', 'b.cbz']
    assert len(image_names(library / 'a.epub')) >= 4
    assert second.read_bytes() == before


def test_unreadable_page_keeps_original(recbz, library):
    book = make_archive(library / 'book.cbz', extra=[('004.jpg', b'not an image')])
    before = book.read_bytes()
    assert recbz('-O', book).returncode == 2
    assert book.read_bytes() == before
    assert names(library) == ['book.cbz']


def test_no_pages_left_keeps_original(recbz, library):
    book = make_archive(library / 'book.cbz', 0, extra=[('001.jpg', b'not an image')])
    before = book.read_bytes()
    assert recbz('-O', '--force', book).returncode == 2
    assert book.read_bytes() == before


def fail(savepath, *args):
    with open(savepath, 'wb') as file:
        file.write(b'partial')
    raise OSError('disk full')


def corrupt(savepath, *args):
    with open(savepath, 'wb') as file:
        file.write(b'not a zip')


def lose_page(savepath, *args):
    with zipfile.ZipFile(savepath, 'w') as archive:
        archive.writestr('001.jpeg', image())


@pytest.mark.parametrize('writer', [fail, corrupt, lose_page])
@pytest.mark.parametrize('book_format', ['cbz', 'epub'])
def test_failed_write_keeps_original(monkeypatch, tmp_path, library, writer, book_format):
    monkeypatch.setattr(config, 'overwrite', True)
    monkeypatch.setattr(config, 'processes', 1)
    monkeypatch.setattr(config, 'archive_format', book_format)
    monkeypatch.setattr(reCBZ.archive, 'write_zip', writer)
    monkeypatch.setattr(reCBZ.archive, 'write_epub', writer)
    monkeypatch.chdir(tmp_path)
    book = make_archive(library / 'book.cbz')
    before = book.read_bytes()
    with pytest.raises(wrappers.AbortedRepackError):
        wrappers.repack_archive(str(book))
    assert book.read_bytes() == before
    assert names(library) == ['book.cbz']


def test_ebooklib_write_errors_are_raised(monkeypatch, tmp_path, library):
    from ebooklib import epub

    def write_items(self):
        raise OSError('disk full')

    monkeypatch.setattr(epub.EpubWriter, '_write_items', write_items)
    monkeypatch.setattr(config, 'processes', 1)
    book = reCBZ.archive.ComicArchive(str(make_archive(library / 'book.cbz')))
    book.convert_pages()
    with pytest.raises(OSError, match='disk full'):
        reCBZ.archive.write_epub(str(tmp_path / 'out.epub'), book.fetch_chapters(), 'title')
