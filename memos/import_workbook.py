"""Read the two-column memo workbook without evaluating spreadsheet formulas."""
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException
from lxml.etree import XMLSyntaxError
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_UNPACKED_BYTES = 12 * 1024 * 1024
MAX_ROWS = 500


class MemoWorkbookError(ValueError):
    pass


def _read_rows(workbook):
    sheet = workbook.worksheets[0]
    sheet.reset_dimensions()
    rows = sheet.iter_rows(max_col=2)
    header = next(rows, ())
    labels = tuple(cell.value.strip() if isinstance(cell.value, str) else cell.value for cell in header)
    if labels not in (('正文', '标签'), ('正文', None)):
        raise MemoWorkbookError('第一行请填写「正文」「标签」，也可下载模板。')

    parsed = []
    for row_number, (content, tag) in enumerate(rows, start=2):
        if row_number > MAX_ROWS + 1:
            raise MemoWorkbookError(f'请在表格的前 {MAX_ROWS} 个数据行内填写闪念。')
        if all(cell.value is None for cell in (content, tag)):
            continue
        if any(cell.data_type in {'f', 'e'} or (cell.value is not None and not isinstance(cell.value, str))
               for cell in (content, tag)):
            parsed.append({'row_number': row_number, 'status': 'invalid', 'message': '正文和标签请填写纯文本。'})
            continue
        parsed.append({'row_number': row_number, 'content': content.value or '', 'tag': tag.value or ''})
    return parsed


def read_memo_workbook(upload):
    if not upload or not upload.name.lower().endswith('.xlsx'):
        raise MemoWorkbookError('请选择 .xlsx 文件。')
    if upload.size > MAX_FILE_BYTES:
        raise MemoWorkbookError('文件大小不能超过 2 MB。')

    try:
        with ZipFile(upload) as archive:
            entries = archive.infolist()
            if len(entries) > 300 or sum(entry.file_size for entry in entries) > MAX_UNPACKED_BYTES:
                raise MemoWorkbookError('工作簿内容过多，请拆分后再上传。')
            if 'xl/workbook.xml' not in archive.namelist() or 'xl/vbaProject.bin' in archive.namelist():
                raise MemoWorkbookError('请选择有效的 .xlsx 工作簿。')
        upload.seek(0)
        workbook = load_workbook(upload, read_only=True, keep_links=False)
        try:
            return _read_rows(workbook)
        finally:
            workbook.close()
    except MemoWorkbookError:
        raise
    except (DefusedXmlException, ParseError, XMLSyntaxError):
        raise MemoWorkbookError('工作簿格式无效，请另存为新的 .xlsx 文件。') from None
    except (BadZipFile, InvalidFileException, KeyError, IndexError, ValueError, TypeError,
            OverflowError, OSError, RuntimeError, NotImplementedError):
        raise MemoWorkbookError('无法读取工作簿，请另存为 .xlsx 文件后再试。') from None
