from io import BytesIO
from unittest import TestCase
from zipfile import ZipFile

from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook

from .import_workbook import MAX_ROWS, MemoWorkbookError, read_memo_workbook


class MemoWorkbookTests(TestCase):
    def workbook(self, rows):
        workbook = Workbook()
        for row in rows:
            workbook.active.append(row)
        data = BytesIO()
        workbook.save(data)
        return SimpleUploadedFile('memos.xlsx', data.getvalue())

    def test_retains_markdown_line_breaks_and_sheet_row_numbers(self):
        rows = read_memo_workbook(self.workbook([
            ['正文', '标签'],
            ['**想法**\n第二行', '笔记/灵感'],
            [],
            ['下一条'],
        ]))
        self.assertEqual(rows, [
            {'row_number': 2, 'content': '**想法**\n第二行', 'tag': '笔记/灵感'},
            {'row_number': 4, 'content': '下一条', 'tag': ''},
        ])

    def test_accepts_only_content_header_and_rejects_formulas_as_row_errors(self):
        rows = read_memo_workbook(self.workbook([['正文'], ['=1+1'], ['文本']]))
        self.assertEqual(rows[0]['status'], 'invalid')
        self.assertEqual(rows[1]['content'], '文本')

    def test_rejects_invalid_workbook_and_excess_rows(self):
        with self.assertRaises(MemoWorkbookError):
            read_memo_workbook(SimpleUploadedFile('memos.xlsx', b'not a workbook'))
        with self.assertRaises(MemoWorkbookError):
            read_memo_workbook(self.workbook([['正文']] + [['闪念']] * (MAX_ROWS + 1)))

    def test_rejects_workbook_with_xml_entities(self):
        upload = self.workbook([['正文'], ['想法']])
        modified = BytesIO()
        with ZipFile(upload) as source, ZipFile(modified, 'w') as destination:
            for name in source.namelist():
                content = source.read(name)
                if name == 'xl/worksheets/sheet1.xml':
                    content = b'<!DOCTYPE worksheet [<!ENTITY sample "entity">]>' + content.replace(
                        '想法'.encode(), b'&sample;',
                    )
                destination.writestr(name, content)
        with self.assertRaises(MemoWorkbookError):
            read_memo_workbook(SimpleUploadedFile('memos.xlsx', modified.getvalue()))
