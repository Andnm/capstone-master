# Tests for Booking URL rewriting, room option parsing, tax parsing and Excel export
import io
import zipfile
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import openpyxl

from app.scraper.artifacts import save_page_artifacts
from app.scraper.booking_scraper import (
    _browser_network_failure, _extract_price, _extract_rooms, _extract_tax_info, _get_room_name,
    _not_bookable_message,
)
from app.scraper.errors import ErrorCode
from app.scraper.export import build_run_export_xlsx
from app.scraper.job_runner import inspect_hotel_list_excel, parse_hotel_list_excel
from app.scraper.parser import infer_max_occupancy
from app.scraper.reference import (
    is_reference_candidate_eligible, rate_plan_key, room_identity_key, select_best_match,
)
from app.scraper.transform import build_price_observations
from app.scraper.url_utils import build_scrape_url, set_checkin_checkout


def test_date_rewrite_keeps_valid_query_when_checkin_is_first_param():
    result = set_checkin_checkout(
        'https://www.booking.com/hotel/vn/example.html?checkin=2025-01-01&checkout=2025-01-02',
        '2026-08-16',
        '2026-08-17',
    )
    query = parse_qs(urlparse(result).query)
    assert query['checkin'] == ['2026-08-16']
    assert query['checkout'] == ['2026-08-17']


def test_scrape_url_normalizes_occupancy_currency_and_language():
    result = build_scrape_url(
        'https://www.booking.com/hotel/vn/example.html?no_rooms=4&group_adults=8&room1=A&room2=A&age=0&req_age=0',
        '2026-08-16',
        '2026-08-17',
    )
    query = parse_qs(urlparse(result).query)
    assert query['no_rooms'] == ['1']
    assert query['group_adults'] == ['2']
    assert query['group_children'] == ['0']
    assert query['room1'] == ['A,A']
    assert 'room2' not in query
    assert 'age' not in query
    assert 'req_age' not in query
    assert query['selected_currency'] == ['VND']
    assert query['lang'] == ['vi']


def test_scrape_url_drops_stale_tracking_and_session_parameters():
    result = build_scrape_url(
        'https://www.booking.com/hotel/vn/example.vi.html?aid=1&label=old&sid=stale&srpvid=old',
        '2026-08-29',
        '2026-08-30',
    )
    query = parse_qs(urlparse(result).query)

    assert 'aid' not in query
    assert 'label' not in query
    assert 'sid' not in query
    assert 'srpvid' not in query
    assert query['checkin'] == ['2026-08-29']


def test_excel_reader_does_not_require_dimension_metadata(tmp_path):
    source = tmp_path / 'source.xlsx'
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = 'Phú Quốc'
    sheet.append(['Tên khách sạn', 'Link'])
    sheet.append(['Example', 'https://www.booking.com/hotel/vn/example.vi.html'])
    workbook.save(source)

    without_dimension = tmp_path / 'without_dimension.xlsx'
    with zipfile.ZipFile(source, 'r') as input_zip, zipfile.ZipFile(without_dimension, 'w') as output_zip:
        for entry in input_zip.infolist():
            content = input_zip.read(entry.filename)
            if entry.filename == 'xl/worksheets/sheet1.xml':
                content = content.replace(b'<dimension ref="A1:B2"/>', b'')
            output_zip.writestr(entry, content)

    preflight = inspect_hotel_list_excel(str(without_dimension))
    parsed = parse_hotel_list_excel(str(without_dimension))
    assert preflight['valid_links'] == 1
    assert preflight['sheets'][0]['city'] == 'Phú Quốc'
    assert len(parsed) == 1


def test_room_options_are_not_deduplicated_by_room_type_norm():
    raw = {
        'rooms': [
            {
                'room_type_raw': 'Phòng Standard',
                'max_occupancy': 2,
                'price_per_night': 1_000_000,
                'original_price': None,
                'discount_percent': None,
                'bed_options': '1 giường đôi',
                'room_area': '20 m²',
                'price_includes_tax': True,
                'taxes_fees': None,
                'facility_lines': ['Không hoàn tiền'],
            },
            {
                'room_type_raw': 'Phòng Standard',
                'max_occupancy': 2,
                'price_per_night': 1_100_000,
                'original_price': None,
                'discount_percent': None,
                'bed_options': '1 giường đôi',
                'room_area': '20 m²',
                'price_includes_tax': True,
                'taxes_fees': None,
                'facility_lines': ['Miễn phí hủy'],
            },
        ]
    }
    records = build_price_observations(
        raw, 'example', 1, 'manual', datetime(2026, 8, 5, 12, 0),
        '2026-08-16', '2026-08-17',
    )
    assert len(records) == 2
    assert [record['room_option_index'] for record in records] == [0, 1]
    assert len({record['room_option_key'] for record in records}) == 2
    assert sum(record['is_reference_room'] for record in records) == 0


def test_exact_raw_room_options_are_deduplicated_before_persistence():
    room = {
        'room_type_raw': 'Heritage Suite Ocean View - Sunworld Combo',
        'max_occupancy': 2,
        'price_per_night': 5_894_200,
        'original_price': 9_068_000,
        'discount_percent': 35,
        'bed_options': '1 giường đôi cực lớn và 1 giường sofa',
        'room_area': '62 m²',
        'price_includes_tax': True,
        'taxes_fees': None,
        'facility_lines': ['Bao gồm bữa sáng', 'Không hoàn tiền'],
    }
    raw = {
        'rooms': [dict(room), dict(room)],
        'diagnostics': {'parsed_options_count': 2},
    }

    records = build_price_observations(
        raw, 'the-imperial-vung-tau', 9, 'manual', datetime(2026, 8, 16, 16, 17),
        '2026-08-20', '2026-08-21',
    )

    assert len(records) == 1
    assert records[0]['room_option_index'] == 0
    assert raw['diagnostics']['duplicate_options_count'] == 1


def test_infer_max_occupancy_prefers_explicit_room_name():
    assert infer_max_occupancy('Phòng 3 Người Nhìn Ra Thành Phố', 2) == 3
    assert infer_max_occupancy('Comfort Quadruple Room', 2) == 4
    assert infer_max_occupancy('Phòng Deluxe', 2) == 2


class _TaxRow:
    text = ''

    def __init__(self, text):
        self._text = text

    def get_attribute(self, name):
        return self._text if name == 'textContent' else None


def test_tax_parser_does_not_invent_tax_amount():
    amount, includes = _extract_tax_info(_TaxRow('VND 1.500.000 Đã bao gồm thuế và phí'))
    assert amount is None
    assert includes is True


def test_tax_parser_marks_separately_added_vnd_tax_as_not_included():
    amount, includes = _extract_tax_info(
        _TaxRow('VND 2.755.000 +VND\u00a0369.170 thuế và phí')
    )
    assert amount == 369_170
    assert includes is False


class _HiddenElement:
    text = ''

    def __init__(self, text_content):
        self.text_content = text_content

    def get_attribute(self, name):
        return self.text_content if name == 'textContent' else None


class _HiddenContainer:
    def __init__(self, child):
        self.child = child

    def find_element(self, by, selector):
        return self.child


def test_hidden_booking_rate_uses_dom_text_content():
    room_header = _HiddenContainer(_HiddenElement('  Phòng Giường Đôi Hạng Tiết Kiệm\n'))
    price_row = _HiddenContainer(_HiddenElement('\nVND\u00a0550.000\n'))

    assert _get_room_name(room_header) == 'Phòng Giường Đôi Hạng Tiết Kiệm'
    assert _extract_price(price_row, ['.bui-price-display__value']) == 550_000


def test_export_contains_tax_and_audit_columns():
    content = build_run_export_xlsx(7, [{
        'hotel_id': 'example',
        'hotel_name': 'Example Hotel',
        'room_option_index': 0,
        'room_option_key': 'a' * 64,
        'taxes_fees': None,
        'price_includes_tax': True,
        'raw_options_count': 1,
        'saved_options_count': 1,
    }])
    workbook = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
    sheet = workbook.active
    headers = [cell.value for cell in sheet[1]]
    assert 'Thuế/phí tách riêng (VND)' in headers
    assert 'Giá đã gồm thuế/phí' in headers
    assert 'Option trùng đã bỏ' in headers
    assert 'URL cào thực tế' in headers
    assert sheet.auto_filter.ref == sheet.dimensions


def test_export_includes_separate_issue_sheet():
    content = build_run_export_xlsx(8, [], [{
        'id': 3,
        'hotel_name_hint': 'Dead Hotel',
        'hotel_name': None,
        'checkin_date': '2026-08-17',
        'status': 'error',
        'raw_options_count': 0,
        'saved_options_count': 0,
        'hotel_link': 'https://www.booking.com/hotel/vn/dead.html',
        'error_message': 'Link chỗ nghỉ không còn mở được',
    }])
    workbook = openpyxl.load_workbook(io.BytesIO(content), data_only=True)

    assert workbook.sheetnames == ['crawl_run_8', 'item_issues']
    issue_sheet = workbook['item_issues']
    assert issue_sheet['B2'].value == 'Dead Hotel'
    assert issue_sheet['E2'].value == 'error'
    assert issue_sheet['I2'].value == 'Link chỗ nghỉ không còn mở được'


class _MissingHeaderRow:
    def find_elements(self, by, selector):
        return []


class _SingleRowDriver:
    def find_elements(self, by, selector):
        return [_MissingHeaderRow()] if selector == 'tr.js-rt-block-row' else []


def test_parser_completeness_accounts_for_every_candidate():
    result = {'rooms': []}
    diagnostics = _extract_rooms(_SingleRowDriver(), result)

    assert diagnostics['candidate_rate_count'] == 1
    assert diagnostics['parsed_options_count'] == 0
    assert diagnostics['rejected_options_count'] == 1
    assert diagnostics['rejected_options'][0]['reason_code'] == 'missing_room_header'


def test_reference_match_uses_stable_room_and_rate_plan_identity():
    room = {
        'room_type_raw': 'Phòng Deluxe Hướng Biển',
        'max_occupancy': 2,
        'bed_config': '1 giường đôi',
        'room_area': '28 m²',
        'breakfast_included': True,
        'free_cancellation': True,
        'cancellation_policy': 'Miễn phí hủy',
    }
    room['room_identity_key'] = room_identity_key(room)
    room['rate_plan_key'] = rate_plan_key(room)
    reference = {
        **room,
        'room_type_anchor_raw': room['room_type_raw'],
    }

    assert select_best_match([room], reference) == (0, 'exact', 1.0)


def test_reference_coverage_is_item_based_and_requires_unique_option_per_item():
    candidate = {
        'distinct_run_count': 4,
        'observation_count': 4,
        'distinct_item_count': 4,
        'item_coverage': 0.20,
    }
    assert not is_reference_candidate_eligible(candidate, min_runs=3, min_coverage=0.80)

    candidate.update(observation_count=16, distinct_item_count=16, item_coverage=0.80)
    assert is_reference_candidate_eligible(candidate, min_runs=3, min_coverage=0.80)

    candidate.update(observation_count=17)
    assert not is_reference_candidate_eligible(candidate, min_runs=3, min_coverage=0.80)


class _TextElement:
    def __init__(self, text, displayed=True):
        self.text = text
        self.displayed = displayed

    def get_attribute(self, name):
        return self.text if name == 'textContent' else None

    def is_displayed(self):
        return self.displayed


class _NotBookableDriver:
    def find_elements(self, by, selector):
        if selector == '.non-bookable-container .error':
            return [_TextElement(
                'Chúng tôi rất tiếc, hiện tại việc đặt phòng tại khách sạn này không thể thực hiện được.'
            )]
        return []


def test_property_not_bookable_is_detected_separately_from_sold_out():
    message = _not_bookable_message(_NotBookableDriver())
    assert message is not None
    assert 'không thể thực hiện được' in message


class _CurrentNotBookableDriver:
    def find_elements(self, by, selector):
        if selector == '.non-bookable-container':
            return [_TextElement(
                'Xin lỗi bạn, hiện tại không thể đặt phòng tại chỗ nghỉ này trên trang web chúng tôi. '
                'Nhưng đừng lo, bạn vẫn có thể tìm thấy nhiều chỗ nghỉ gần đây.'
            )]
        return []


def test_current_booking_not_bookable_wording_is_detected():
    message = _not_bookable_message(_CurrentNotBookableDriver())
    assert message is not None
    assert 'không thể đặt phòng tại chỗ nghỉ này' in message


class _HiddenNotBookableDriver:
    def find_elements(self, by, selector):
        if selector == '.non-bookable-container':
            return [_TextElement(
                'Hiện tại không thể đặt phòng tại chỗ nghỉ này trên trang web chúng tôi.',
                displayed=False,
            )]
        return []


def test_hidden_not_bookable_banner_is_ignored():
    assert _not_bookable_message(_HiddenNotBookableDriver()) is None


class _RoomsAndBannerDriver:
    def find_elements(self, by, selector):
        if selector == 'tr.js-rt-block-row':
            return [_TextElement('Phòng Deluxe')]
        if selector == '.non-bookable-container':
            return [_TextElement(
                'Hiện tại không thể đặt phòng tại chỗ nghỉ này trên trang web chúng tôi.'
            )]
        return []


def test_visible_room_rows_veto_stale_not_bookable_banner():
    assert _not_bookable_message(_RoomsAndBannerDriver()) is None


class _ChromeProxyErrorDriver:
    current_url = 'chrome-error://chromewebdata/'

    def execute_script(self, script):
        return 'This site cannot be reached\nERR_TUNNEL_CONNECTION_FAILED'


def test_chrome_proxy_error_page_is_not_treated_as_parser_empty():
    scrape_failure = _browser_network_failure(_ChromeProxyErrorDriver())

    assert scrape_failure is not None
    assert scrape_failure.code == ErrorCode.PROXY_UNAVAILABLE


class _ArtifactDriver:
    page_source = '<html><body>snapshot</body></html>'

    def save_screenshot(self, path):
        with open(path, 'wb') as output:
            output.write(b'png')
        return True


def test_artifact_writer_saves_html_gzip_and_screenshot_when_invoked(tmp_path):
    artifacts = save_page_artifacts(_ArtifactDriver(), str(tmp_path), 11, 22)

    assert artifacts['artifact_html_path'].endswith('11\\22\\page.html.gz')
    assert artifacts['screenshot_path'].endswith('11\\22\\page.png')
