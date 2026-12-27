#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import time
import shutil
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED, BadZipFile
from functools import partial
from pathlib import Path
from itertools import chain
from uuid import uuid4

from PIL import Image, UnidentifiedImageError

import reCBZ
import reCBZ.config as config
from reCBZ.formats import *
from reCBZ.util import mylog, map_workers, worker_sigint_CTRL_C, human_sort

# TODO:
# include docstrings

VALID_BOOK_FORMATS:tuple = ('cbz', 'zip', 'epub', 'mobi')
SOURCE_NAME:str = 'Source'
chapter_prefix:str = 'v' # :) :D C:


def write_zip(savepath, chapters):
    lead_zeroes = len(str(len(chapters)))
    # close even after errors, open files can't be deleted on Windows
    with ZipFile(savepath,'w') as new_zip:
        for i, chapter in enumerate(chapters):
            for page in chapter:

                if len(chapters) > 1: # no parent if there's only one chapter
                    dest = Path(f'{chapter_prefix}{i+1:0{lead_zeroes}d}') / page.rel_path
                else:
                    dest = Path(page.rel_path)
                mylog(f"ZIP: write '{page.name}' to {dest}")
                if config.compress_zip:
                    new_zip.write(page.fp, dest, ZIP_DEFLATED, 9)
                else:
                    new_zip.write(page.fp, dest, ZIP_STORED)
        new_zip.comment = str.encode(config.ZIPCOMMENT)
    return savepath


def write_epub(savepath, chapters, title):
    from reCBZ import epub
    pages = list(chain(*chapters))
    mylog(f'Write .epub: {title}.epub', progress=True)
    if len(chapters) > 1:
        savepath = epub.multi_chapter_epub(title, chapters, savepath)
    else:
        savepath = epub.single_chapter_epub(title, pages, savepath)

    # if Config.compress_zip:
    #     ZipFile(savepath, mode='w', compression=ZIP_DEFLATED, compresslevel=9).write(savepath)
    return savepath


def verify_archive(fp, page_count):
    """Raise OSError unless fp is an intact zip with at least page_count images"""
    try:
        with ZipFile(fp) as new_zip:
            corrupt = new_zip.testzip()
            # a set, because zips allow many files to share the same name, but
            # only one of them can be read back
            names = set(new_zip.namelist())
    except BadZipFile as err:
        raise OSError(f"'{fp}' is not a valid archive") from err
    if corrupt is not None:
        raise OSError(f"'{corrupt}' is corrupt")
    exts = tuple(chain(*(fmt.ext for fmt in FormatList)))
    found = sum(name.lower().endswith(exts) for name in names)
    if found < page_count:
        raise OSError(f'expected {page_count} pages, found {found}')


def write_mobi(savepath, chapters):
    import subprocess
    try:
        subprocess.run(["kindlegen", "", "/dev/null"], capture_output=True)
    except FileNotFoundError:
        raise OSError("'kindlegen' can't be found. is it installed and in PATH?")
    pass


def get_format_class(name):
    if name in (None, ''): return None
    else:
        try:
            return FormatDict[name]
        except KeyError:
            raise ValueError(f"Invalid format name '{name}'")


@worker_sigint_CTRL_C
def convert_page_worker(task, options):
    # dest has no extension, as it depends on the format
    source, dest = task
    start_t = time.perf_counter()
    # page = copy.deepcopy(source)
    page = Page(source.fp) # create a copy

    # ensure file can be opened as image, and that it's a valid format
    try:
        mylog(f'Read file: {page.name}', progress=True)
        log_buff = f'/open:  {page.fp}\n'
        source_fmt = page.fmt
        img = page.img
    except (IOError, UnidentifiedImageError) as err:
        if config.ignore_page_err:
            mylog(f"{page.fp}: can't open file as image, ignoring...'")
            return False, page
        else:
            raise err
    except KeyError as err:
        if config.ignore_page_err:
            mylog(f"{page.fp}: invalid image format, ignoring...'")
            return False, page
        else:
            raise err

    # determine target (new) format
    if options['format']:
        new_fmt = options['format']
    else:
        new_fmt = source_fmt
    page.fmt = new_fmt

    # apply format specific actions
    if new_fmt is Jpeg:
      if not img.mode == 'RGB':
          log_buff += '|trans: mode RGB\n'
          img = img.convert('RGB')

    # transform
    if options['grayscale']:
        log_buff += '|trans: mode L\n' # me lol
        img = img.convert('L')

    if all(options['size']):
        log_buff += f'|trans: resize to {options["size"]}\n'
        width, height = img.size
        new_size = options['size']
        # preserve aspect ratio for landscape images
        if page.landscape:
            new_size = new_size[::-1]
        n_width, n_height = new_size
        # downscaling
        if (width > n_width and height > n_height
            and not options['nodown']):
            img = img.resize((new_size), config.RESAMPLE_TYPE)
        # upscaling
        elif not options['noup']:
            img = img.resize((new_size), config.RESAMPLE_TYPE)

    LossyFmt.quality = options['quality']

    # save
    page.img = img
    ext = page.fmt.ext[0]
    new_fp = Path(f'{dest}{ext}')
    log_buff += f'|trans: {source_fmt.name} -> {new_fmt.name}\n'
    page.save(new_fp)

    end_t = time.perf_counter()
    elapsed = f'{end_t-start_t:.2f}s'
    mylog(f'{log_buff}\\write: {new_fp}: took {elapsed}')
    mylog(f'Save file: {new_fp.name}', progress=True)
    return True, page


class Page():
    def __init__(self, file_name):
        self._set_path(file_name)
        self._img:Image.Image
        self._fmt = None
        self._closed = True

    def _set_path(self, file_name):
        self.fp = Path(file_name)
        # i tried for hours but windows can't correctly pickle the
        # GLOBAL_CACHEDIR, it's not thread safe for whatever reason. some
        # instances will init with a new UUID which can't be compared.
        # this is the least hacky way I could come up with to keep Unix parity
        uuid_part = [part for part in self.fp.parts if reCBZ.CACHE_PREFIX in part]
        global_cache = Path(tempfile.gettempdir()) / uuid_part[0]
        self.local_cache = global_cache / self.fp.relative_to(global_cache).parts[0]
        self.rel_path = self.fp.relative_to(self.local_cache)
        self.name = str(self.fp.name)
        self.stem = str(self.fp.stem)

    @property
    def fmt(self):
        if self._fmt is not None:
            return self._fmt
        else:
            PIL_fmt = self.img.format
            if PIL_fmt is None:
                raise KeyError(f"Image.format returned None")
            elif PIL_fmt == "PNG":
                return Png
            elif PIL_fmt == "JPEG":
                return Jpeg
            elif PIL_fmt == "WEBP":
                # https://github.com/python-pillow/Pillow/discussions/6716
                with open(self.fp, "rb") as file:
                    if file.read(16)[-1:] == b"L":
                        return WebpLossless
                    else:
                        return WebpLossy
            else:
                raise KeyError(f"'{PIL_fmt}': invalid format")

    @fmt.setter
    def fmt(self, new):
        self._fmt = new

    @property
    def img(self):
        if self._closed:
            self._img = Image.open(self.fp)
            self._closed = False
            return self._img
        else:
            return self._img

    @img.setter
    def img(self, new:Image.Image):
        self._img = new
        self._closed = False

    @property
    def size(self):
        return self.img.size

    @property
    def landscape(self):
        if self.size[0] > self.size[1]:
            return True
        else:
            return False

    def save(self, dest):
        self.fmt.save(self.img, dest)
        self._set_path(dest)
        self._img.close()
        self._closed = True

    def __reduce__(self):
        # pickle pee. pum pa rum
        # https://stackoverflow.com/q/19855156/
        return (self.__class__, (self.fp, ))


class ComicArchive():
    def __init__(self, filename:str):
        mylog('Archive: __init__')
        if Path(filename).exists():
            self.fp:Path = Path(filename)
        else:
            raise ValueError(f"{filename}: invalid path")
        self._page_opt = {}
        self._page_opt['format'] = get_format_class(config.img_format)
        self._page_opt['quality'] = config.img_quality
        self._page_opt['size'] = config.img_size
        self._page_opt['grayscale'] = config.grayscale
        self._page_opt['noup'] = config.no_upscale
        self._page_opt['nodown'] = config.no_downscale
        self._index:list = []
        self._chapter_lengths = []
        self._chapters = []
        self._bad_files = []
        self._cachedir = Path(tempfile.mkdtemp(prefix='book_', dir=reCBZ.GLOBAL_CACHEDIR))
        self._converted_dirs = []
        self._extracted = False

    @property
    def bad_files(self):
        return self._bad_files

    def fetch_pages(self):
        if not self._extracted:
            self._index = list(self.extract())
            self._extracted = True
        return self._index

    def fetch_chapters(self):
        # ensure it's a copy, so we can't delete the original objects
        index_copy = [page for page in self.fetch_pages()]
        if len(self._chapter_lengths) == 0:
            self._chapter_lengths = [len(index_copy)]
        chapters = []
        for length in self._chapter_lengths:
            chapters.append(index_copy[:length])
            del index_copy[:length]
        return chapters

    def extract(self, count:int=0, raw:bool=False) -> tuple:
        try:
            source_zip = ZipFile(self.fp)
        except BadZipFile as err:
            raise ValueError(f"Fatal: '{self.fp}': not a zip file")

        compressed_files = source_zip.namelist()
        assert len(compressed_files) >= 1, 'no files in archive'
        if count > 0:
            # select x images from the middle of the archive, in increments of 2
            if count * 2 > len(compressed_files):
                raise ValueError(f"{self.fp} is smaller than samples * 2")
            delta = int(len(compressed_files) / 2)
            compressed_files = compressed_files[delta-count:delta+count:2]

        mylog(f'Extracting: {self.fp}', progress=True)
        for file in compressed_files:
            source_zip.extract(file, self._cachedir)

        # god bless you Georgy https://stackoverflow.com/a/50927977/
        raw_paths = tuple(filter(Path.is_file, Path(self._cachedir).rglob('*')))
        # solves the need to invert files in EPUB, where the destination can't
        # be inferred from the original filepath. critical, because files are
        # randomly ordered on Windows (probably due to the ZLIB implementation)
        sorted_paths = tuple(human_sort(raw_paths))
        sorted_pages = tuple(Page(path) for path in sorted_paths)

        mylog('', progress=True)
        if raw: return sorted_paths
        else: return sorted_pages

    def add_chapter(self, second_archive, start=None, end=None) -> tuple:
        try:
            assert isinstance(second_archive, ComicArchive)
        except AssertionError:
            raise ValueError('second_archive is not an instance of Archive')

        new_chapter = second_archive.fetch_pages()
        if start:
            try:
                assert type(start) is int
            except AssertionError:
                raise ValueError('start must be an integer')
            # can raise IndexError but we want it to do so
            new_chapter = new_chapter[start:]
        if end:
            try:
                assert type(start) is int
            except AssertionError:
                raise ValueError('end must be an integer')
            new_chapter = new_chapter[:end]

        # ensure chapter1 is populated
        self.fetch_chapters()
        self._chapter_lengths.append(len(new_chapter))
        self._index.extend(new_chapter)
        return tuple(self.fetch_pages())

    def _plan_conversion(self, pages) -> list:
        """Pair each page with a unique destination, without extension. Never
        the source directory, as pages could overwrite others not yet read"""
        new_dirs = {}
        taken = set()
        tasks = []
        for page in pages:
            # books may contain the same paths, so each needs its own directory
            if page.local_cache not in new_dirs:
                new_dir = Path(tempfile.mkdtemp(prefix='conv_', dir=reCBZ.GLOBAL_CACHEDIR))
                new_dirs[page.local_cache] = new_dir
                self._converted_dirs.append(new_dir)
            parent = new_dirs[page.local_cache] / page.rel_path.parent
            parent.mkdir(parents=True, exist_ok=True)
            # pages which differ only by extension would become the same file
            dest = parent / page.stem
            i = 2
            while str(dest).lower() in taken:
                dest = parent / f'{page.stem}_{i}'
                i += 1
            taken.add(str(dest).lower())
            tasks.append((page, dest))
        return tasks

    def convert_pages(self, fmt=None, quality=None, grayscale=None, size=None) -> tuple:
        # TODO assert values are the right type
        options = dict(self._page_opt)
        if fmt is not None: options['format'] = get_format_class(fmt)
        if quality is not None: options['quality'] = int(quality)
        if grayscale is not None: options['grayscale'] = bool(grayscale)
        if size is not None: options['size'] = size

        worker = partial(convert_page_worker, options=options)
        chapters = self.fetch_chapters()
        results = map_workers(worker, self._plan_conversion(self.fetch_pages()))

        self._bad_files = [item[1].fp for item in results if item[0] is False]
        self._index = [item[1] for item in results if item[0]]
        # discarded files no longer count towards the length of their chapter
        converted = iter(results)
        lengths = [sum(next(converted)[0] for _ in chapter) for chapter in chapters]
        self._chapter_lengths = [length for length in lengths if length > 0]
        mylog('', progress=True)
        return tuple(self._index)

    def compute_fmt_sizes(self) -> tuple:
        def compute_single_fmt(sample_pages, cachedir, fmt) -> tuple:
            fmtdir = Path.joinpath(cachedir, fmt.name)
            Path.mkdir(fmtdir)

            options = dict(self._page_opt) # ensure it's a copy
            options['format'] = fmt
            worker = partial(convert_page_worker, options=options)
            tasks = [(page, fmtdir / str(i)) for i, page in enumerate(sample_pages)]
            results = map_workers(worker, tasks)

            # pages don't need to be sorted here, as they're discarded
            converted_pages = [item[1] for item in results if item[0]]
            nbytes = sum(page.fp.stat().st_size for page in converted_pages)
            return nbytes, fmt.desc, fmt.name

        # extract images and compute their original size
        # manually call extract so we don't overwrite _pages cache
        source_pages = self.extract(count=config.samples_count)
        nbytes = sum(page.fp.stat().st_size for page in source_pages)
        mylog(f'reference format: {source_pages[0].name}')
        source_fmt = source_pages[0].fmt
        source_fsize = [nbytes, f'{SOURCE_NAME} ({source_fmt.desc})',
                        source_fmt.name]

        # compute the size of each format after converting.
        # one thread per individual format. n processes per thread
        fmt_fsizes = []
        worker = partial(compute_single_fmt, source_pages, self._cachedir)
        results = map_workers(worker, config.allowed_page_formats(), multithread=True)
        fmt_fsizes.extend(results)

        # finally, compare
        # in multidepth lists, sorted compares the first element by default :)
        sorted_fmts = list(sorted(fmt_fsizes))
        sorted_fmts.insert(0, source_fsize)
        mylog(str(sorted_fmts))
        mylog('', progress=True)
        return tuple(sorted_fmts)

    def output_path(self, book_format='cbz', file_name:str='') -> Path:
        """Where write_archive will save. Writes to the current dir by default"""
        if file_name == '':
            file_name = self.fp.stem
        if book_format == 'epub' and config.ebook_profile is not None:
            return Path(f'{file_name}{config.ebook_profile.epub_ext}')
        return Path(f'{file_name}.{book_format}')

    def write_archive(self, book_format='cbz', file_name:str='') -> str:
        """Any existing file is only replaced after the new one is verified"""
        if book_format not in VALID_BOOK_FORMATS:
            raise ValueError(f"Invalid format '{book_format}'")

        if book_format == 'mobi':
            raise NotImplementedError

        new_path = self.output_path(book_format, file_name)
        parent = new_path.parent
        if not parent.is_dir():
            raise ValueError(f"Parent folder '{parent}' does not exist")

        chapters = self.fetch_chapters()
        page_count = sum(len(chapter) for chapter in chapters)
        if page_count == 0:
            raise OSError('no pages to write')

        # same directory, since files can't be moved atomically between disks
        temp_path = parent / f'.reCBZ_{uuid4().hex}.tmp'
        try:
            if book_format == 'epub':
                title = Path(file_name).name if file_name else self.fp.stem
                write_epub(str(temp_path), chapters, title)
            else:
                write_zip(str(temp_path), chapters)
            verify_archive(temp_path, page_count)
            mylog(f'Write .{book_format}: {new_path}', progress=True)
            os.replace(temp_path, new_path)
        finally:
            temp_path.unlink(missing_ok=True)
        return str(new_path)

    def add_page(self, fp, index=-1):
        try:
            assert Path(fp).exists()
            Page(fp)
        except AssertionError:
            raise ValueError(f"can't open {fp}")
        # we want the IndexError
        self._index.insert(index, fp)

    def remove_page(self, index):
        return self._index.pop(index)

    def cleanup(self):
        for cachedir in (self._cachedir, *self._converted_dirs):
            if cachedir.exists():
                mylog(f'cleanup(): {cachedir}')
                try:
                    shutil.rmtree(cachedir)
                except PermissionError:
                    mylog(f"PermissionError, couldn't clean {cachedir}")
