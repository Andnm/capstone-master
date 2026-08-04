# Selenium scraper for one Booking.com hotel page: rooms, prices, sold-out and dead links
import json
import re
import time
from datetime import datetime

from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

from app.scraper.driver import get_driver
from app.scraper.parser import _nfc
from app.scraper.url_utils import force_vnd_currency

_SOLD_OUT_PHRASES = [
    "không có phòng trống",
    "không còn phòng trống",
    "sold out",
    "no availability",
]


def _extract_json_ld(driver):
    data = {}
    try:
        scripts = driver.find_elements(By.XPATH, '//script[@type="application/ld+json"]')
        for script in scripts:
            try:
                parsed = json.loads(script.get_attribute('innerHTML'))
                if isinstance(parsed, dict):
                    data.update(parsed)
            except Exception:
                continue
    except Exception:
        pass
    return data


_SOLD_OUT_SELECTORS = ['#no_availability_msg', '.no_availability_msg_light', '#no_av_rooms']


def _looks_sold_out(driver) -> bool:
    for selector in _SOLD_OUT_SELECTORS:
        try:
            if driver.find_elements(By.CSS_SELECTOR, selector):
                return True
        except Exception:
            continue

    try:
        body_text = _nfc(driver.find_element(By.TAG_NAME, 'body').text.lower())
        return any(phrase in body_text for phrase in _SOLD_OUT_PHRASES)
    except Exception:
        return False


def scrape_booking_hotel(url: str, checkin: str, checkout: str) -> tuple:
    driver = None
    forced_url = force_vnd_currency(url)

    try:
        driver = get_driver(is_headless=True)
        driver.set_page_load_timeout(60)

        max_retries = 3
        for attempt in range(max_retries):
            try:
                driver.get(forced_url)
                if attempt == 0:
                    vietnamese_cookies = [
                        {'name': 'booked_before', 'value': '1'},
                        {'name': 'currency', 'value': 'VND'},
                        {'name': 'language', 'value': 'vi'},
                        {'name': 'country', 'value': 'vn'},
                        {'name': 'selected_currency', 'value': 'VND'},
                        {'name': 'lang', 'value': 'vi'},
                    ]
                    for cookie in vietnamese_cookies:
                        try:
                            driver.add_cookie(cookie)
                        except Exception:
                            pass
                WebDriverWait(driver, 30).until(
                    EC.presence_of_element_located(
                        (By.CSS_SELECTOR, 'h2.pp-header__title, h1, [data-testid="price-and-discounted-price"]')
                    )
                )
                break
            except Exception:
                if attempt < max_retries - 1:
                    time.sleep(5)

        time.sleep(3)

        result = {
            'hotel_name': None,
            'hotel_link': forced_url,
            'address': None,
            'latitude': None,
            'longitude': None,
            'review_score': None,
            'review_count': None,
            'popular_facilities': [],
            'amenity_count_text': None,
            'is_sold_out': False,
            'rooms': [],
        }

        json_ld = _extract_json_ld(driver)
        if json_ld:
            if 'name' in json_ld:
                result['hotel_name'] = json_ld.get('name')
            aggregate = json_ld.get('aggregateRating') or {}
            if aggregate.get('ratingValue'):
                try:
                    result['review_score'] = float(str(aggregate['ratingValue']).replace(',', '.'))
                except Exception:
                    pass
            if aggregate.get('reviewCount'):
                try:
                    result['review_count'] = int(re.sub(r'[^\d]', '', str(aggregate['reviewCount'])))
                except Exception:
                    pass
            address_obj = json_ld.get('address')
            if isinstance(address_obj, dict):
                addr_parts = [
                    address_obj.get('streetAddress'),
                    address_obj.get('addressLocality'),
                    address_obj.get('addressRegion'),
                ]
                result['address'] = ", ".join([p for p in addr_parts if p])
            elif isinstance(address_obj, str):
                result['address'] = address_obj
            geo_obj = json_ld.get('geo')
            if isinstance(geo_obj, dict):
                try:
                    result['latitude'] = float(geo_obj.get('latitude'))
                    result['longitude'] = float(geo_obj.get('longitude'))
                except Exception:
                    pass

        if not result['hotel_name']:
            for selector in ['h2.pp-header__title', 'h1[data-testid="title"]', 'h1']:
                try:
                    element = driver.find_element(By.CSS_SELECTOR, selector)
                    text = element.text.strip()
                    if text and len(text) >= 3:
                        result['hotel_name'] = text
                        break
                except Exception:
                    continue

        if not result['address']:
            for selector in ['[data-node_tt_id="location_score_tooltip"]', '.hp_address_subtitle',
                              '[data-testid="address"]']:
                try:
                    el = driver.find_element(By.CSS_SELECTOR, selector)
                    text = el.text.strip()
                    if text:
                        result['address'] = text
                        break
                except Exception:
                    continue

        try:
            facility_wrapper = driver.find_element(
                By.CSS_SELECTOR, '[data-testid="property-most-popular-facilities-wrapper"]'
            )
            facility_items = facility_wrapper.find_elements(By.CSS_SELECTOR, 'li span.f6b6d2a959')
            for item in facility_items:
                text = _nfc(item.text.strip())
                if text:
                    if 'tiện nghi' in text.lower() and 'tất cả' in text.lower():
                        result['amenity_count_text'] = text
                    else:
                        result['popular_facilities'].append(text)
        except Exception:
            pass

        if _looks_sold_out(driver):
            result['is_sold_out'] = True
            return result, None

        _extract_rooms(driver, result)

        if not result['rooms']:
            return None, "Không tìm thấy phòng nào và không có thông báo hết phòng rõ ràng"

        return result, None

    except Exception as e:
        return None, f"Lỗi: {str(e)}"
    finally:
        if driver:
            try:
                driver.quit()
            except Exception:
                try:
                    driver.service.process.kill()
                except Exception:
                    pass


_ROOM_ROW_FALLBACK_SELECTORS = [
    'table#hprt-table tbody tr',
    '.hprt-table tbody tr',
    'tr[data-block-id]',
    'tr[data-hotel-rounded-price]',
    'tr.js-rt-block-row',
    'tr.hprt-table-row',
    'tr.e2e-hprt-table-row',
    '.hprt-roomtype-block',
    '.hprt-block',
    '.hprt-price-block',
    '.prco-wrapper',
    '.bui-price-display',
    '.hprt-table-cell-roomtype',
    '.hprt-roomtype-link',
    '.hprt-roomtype-icon-link',
    '.hp-rt-group_recommendation',
    '.rt-bed-types',
    '.hprt-facilities-facility',
    '.c-occupancy-icons',
    '.js-average-per-night-price',
    '.js-strikethrough-price',
    '.bui-price-display__value',
    '.hprt-nos-select',
    '.only_x_left',
    '.urgency_message_red',
    '.thisRoomAvailabilityNew',
    '[data-block-id*="_"]',
    '[data-block-id]',
    '.rt-room-type',
    '[data-testid*="room"]',
    '.accommodation-type',
    '.room-recommendation',
    '.bui-room-table__row',
    '.hp-accommodation-block',
    '.hp-room-types__item',
    '.room-info-container',
    '.roomtable',
    '[data-room-id]',
    '.availability-table tr',
    '.room-option',
    '.bicon-room + .bicon__text',
    '.room-details-wrapper',
    '[data-testid="accommodation-option"]',
    '[data-testid="room-option"]',
    '[data-testid="room-info"]',
    '.bui-table__row',
    '.sr-room__title-container',
    '.room-type-block',
]

_ROOM_NAME_SELECTORS = [
    '.hprt-roomtype-link',
    '.hprt-roomtype-icon-link',
    '.hprt-roomtype-name',
    'a[data-room-name]',
    '.room-name',
    '.sr-room__title',
    'h4',
    'h3',
]

_ROOM_SIZE_SELECTORS = [
    '.hprt-facilities-facility[data-name-en="room size"] .bui-badge__text',
    '.hprt-roomtype-icon-info .bui-u-sr-only',
]
_ROOM_SIZE_XPATH_CONTAINS = [
    'contains(text(), "m²")',
    'contains(text(), "m2")',
    'contains(text(), "feet²")',
    'contains(text(), "ft²")',
]

_FACILITY_SELECTORS = [
    '.hprt-table-cell-conditions .bui-list__item',
    '.hprt-conditions-bui .bui-list__item',
    '.bui-list--text .bui-list__item',
    '.hprt-conditions li',
    '.hprt-table-cell-conditions li',
    '.e2e-cancellation[data-testid="cancellation-subtitle"]',
    '.e2e-prepayment[data-testid="prepayment-subtitle"]',
    '.bui-list__description',
    '.hprt-conditions-bui li',
]
_FACILITY_BROADER_SELECTORS = [
    '.bui-list__description strong',
    '.hprt-table-cell-conditions strong',
    '.policy-title',
    '[data-testid="policy-title"]',
]

_PRICE_SELECTORS = [
    '.js-average-per-night-price',
    '.bui-price-display__value .prc-no-css',
    '.bui-price-display__value',
    '.prco-text-nowrap-helper',
    '.prco-f-font-heading',
    '.js-strikethrough-price',
    '.bui-price-display__original',
    '.bui-f-color-destructive',
    '[data-testid="price-and-discounted-price"] .prco-valign-middle-helper',
    '.prco-inline-block-maker-helper',
    '.bui_font_strong',
    '.prco-text-color-bold',
    '.hprt-price-block .bui-price-display',
    '.prco-wrapper .bui-price-display',
    'span[aria-hidden="true"]',
    '.price',
    '.rate',
]

_ORIGINAL_PRICE_SELECTORS = [
    '.bui-price-display__original',
    '.bui-price-display__strikethrough',
    '[data-testid="price-and-discounted-price"] .bui-price-display__strikethrough',
    '.prco-text-stack s',
]

_SCARCITY_SELECTORS = ['.only_x_left', '.urgency_message_red', '.thisRoomAvailabilityNew', '.top_scarcity']
_SCARCITY_XPATH_CONTAINS = ['contains(text(), "Chúng tôi còn")', 'contains(text(), "căn")']


def _extract_rooms(driver, result):
    room_rows = driver.find_elements(By.CSS_SELECTOR, 'tr.js-rt-block-row')
    if not room_rows:
        for selector in _ROOM_ROW_FALLBACK_SELECTORS:
            room_rows = driver.find_elements(By.CSS_SELECTOR, selector)
            if room_rows:
                break

    row_index = 0
    while row_index < len(room_rows):
        row = room_rows[row_index]

        try:
            room_type_cell = row.find_elements(By.CSS_SELECTOR, 'th.hprt-table-cell-roomtype')
        except Exception:
            room_type_cell = []

        if not room_type_cell:
            row_index += 1
            continue

        room_type_header = room_type_cell[0]
        rowspan = 1
        try:
            rowspan_attr = room_type_header.get_attribute('rowspan')
            if rowspan_attr:
                rowspan = int(rowspan_attr)
        except Exception:
            pass

        try:
            room_type_raw = _get_room_name(room_type_header)
            max_occupancy = _get_num_guests(room_type_header, row)
            bed_options = _get_bed_options(room_type_header)
            room_area = _get_room_size(room_type_header)
        except Exception:
            room_type_raw = None
            max_occupancy = None
            bed_options = None
            room_area = None

        for option_idx in range(rowspan):
            if row_index + option_idx >= len(room_rows):
                break
            try:
                pricing_row = room_rows[row_index + option_idx]

                facility_lines = _get_facility_lines(pricing_row)
                scarcity_line = _get_scarcity_text(pricing_row)
                if scarcity_line:
                    facility_lines.append(scarcity_line)

                discount_percent_text = _get_discount_percent(pricing_row)
                price_per_night = _extract_price(pricing_row, _PRICE_SELECTORS)
                if price_per_night is None:
                    price_per_night = _extract_price_from_attr(
                        pricing_row, '.js-average-per-night-price', 'data-price-per-night-raw'
                    )

                original_price = _extract_price(pricing_row, _ORIGINAL_PRICE_SELECTORS)
                if original_price is None:
                    original_price = _extract_price_from_attr(
                        pricing_row, '.js-strikethrough-price', 'data-strikethrough-value'
                    )

                if room_type_raw and price_per_night is not None:
                    result['rooms'].append({
                        'room_type_raw': room_type_raw,
                        'max_occupancy': max_occupancy,
                        'bed_options': bed_options,
                        'room_area': room_area,
                        'price_per_night': price_per_night,
                        'original_price': original_price,
                        'discount_percent': float(discount_percent_text) if discount_percent_text else None,
                        'facility_lines': facility_lines,
                    })
            except Exception:
                continue

        row_index += rowspan


def _get_room_name(room_type_header):
    for selector in _ROOM_NAME_SELECTORS:
        try:
            el = room_type_header.find_element(By.CSS_SELECTOR, selector)
            text = el.text.strip()
            if text and len(text) > 3:
                return text
        except Exception:
            continue
    return None


def _get_num_guests(room_type_header, row):
    try:
        guests_elem = row.find_element(By.CSS_SELECTOR, '.bui-u-sr-only')
        guests_text = _nfc((guests_elem.get_attribute('textContent') or '').strip())
        match = re.search(r'Số người tối đa:\s*(\d+)', guests_text, re.IGNORECASE)
        if not match:
            match = re.search(r'(\d+)\s*người', guests_text, re.IGNORECASE)
        if match:
            return int(match.group(1))
    except Exception:
        pass

    try:
        candidates = room_type_header.find_elements(
            By.CSS_SELECTOR,
            '.hprt-roomtype-occupancy-text, .hprt-roomtype-occupancy-info, '
            '.e2e-gr-title, .maxPersons-container, .c-occupancy-icons',
        )
        for cand in candidates:
            text = _nfc((cand.get_attribute('textContent') or '').strip())
            match = re.search(
                r'(?:Được giới thiệu cho|Max people:|Số người tối đa|Sức chứa)[:\s]*(\d+)', text, re.IGNORECASE
            )
            if not match:
                match = re.search(r'(\d+)\s*người\s*lớn', text, re.IGNORECASE)
            if match:
                return int(match.group(1))
    except Exception:
        pass

    try:
        occupancy_icons = row.find_elements(By.CSS_SELECTOR, '.c-occupancy-icons__adults i.bicon-occupancy')
        if not occupancy_icons:
            occupancy_icons = row.find_elements(By.CSS_SELECTOR, '.c-occupancy-icons__adults .bicon.bicon-occupancy')
        if occupancy_icons:
            return len(occupancy_icons)
    except Exception:
        pass

    try:
        occupancy = row.find_elements(By.CSS_SELECTOR, '.bui-icon.bui-icon--adults')
        if occupancy:
            return len(occupancy)
    except Exception:
        pass

    return None


def _get_bed_options(room_type_header):
    def clean(text):
        text = _nfc(re.sub(r'<svg.*?</svg>', '', text, flags=re.DOTALL).strip())
        text = re.sub(r'\s+', ' ', text).strip()
        return text if text and 'Chọn giường' not in text and 'tùy tình trạng' not in text else None

    try:
        items = room_type_header.find_elements(By.CSS_SELECTOR, '.wholesalers_table__bed_options__text')
        result = [clean(i.text.strip()) for i in items]
        result = [r for r in result if r]
        if result:
            return " hoặc ".join(result)
    except Exception:
        pass

    try:
        bed_lists = room_type_header.find_elements(By.CSS_SELECTOR, '.rt-bed-types')
        options = []
        for ul in bed_lists:
            text = clean((ul.get_attribute('textContent') or '').strip())
            if text:
                options.append(text)
        if options:
            return " hoặc ".join(options)
    except Exception:
        pass

    try:
        result = []
        for elem in room_type_header.find_elements(By.CSS_SELECTOR, '.hprt-roomtype-bed'):
            text = clean((elem.get_attribute('textContent') or '').strip())
            if text:
                result.append(text)
        if result:
            return " hoặc ".join(result)
    except Exception:
        pass

    return None


def _get_room_size(room_type_header):
    for selector in _ROOM_SIZE_SELECTORS:
        try:
            el = room_type_header.find_element(By.CSS_SELECTOR, selector)
            text = (el.get_attribute('textContent') or '').strip()
            parsed = _parse_room_size_text(text)
            if parsed:
                return parsed
        except Exception:
            continue

    for xpath_cond in _ROOM_SIZE_XPATH_CONTAINS:
        try:
            el = room_type_header.find_element(By.XPATH, f'.//*[{xpath_cond}]')
            text = (el.get_attribute('textContent') or '').strip()
            parsed = _parse_room_size_text(text)
            if parsed:
                return parsed
        except Exception:
            continue
    return None


def _parse_room_size_text(text):
    match_m = re.search(r'(\d+)\s*m[²2]?', text, re.IGNORECASE)
    if match_m:
        return f"{match_m.group(1)} m²"
    match_ft = re.search(r'(\d+)\s*(feet²?|ft²?)', text, re.IGNORECASE)
    if match_ft:
        return f"{match_ft.group(1)} ft²"
    return None


def _get_facility_lines(pricing_row):
    facility_lines = []
    for selector in _FACILITY_SELECTORS:
        try:
            elems = pricing_row.find_elements(By.CSS_SELECTOR, selector)
        except Exception:
            continue
        if elems:
            for el in elems:
                text = re.sub(r'^[•\-–—]\s*', '', el.text.strip())
                if text and len(text) > 3:
                    for line in text.split('\n'):
                        line = line.strip()
                        if line and len(line) > 3 and not re.search(r'^\s*\d+[\.,\d]*\s*(VND|USD|EUR)?\s*$', line):
                            facility_lines.append(line)
            break

    if not facility_lines:
        for selector in _FACILITY_BROADER_SELECTORS:
            try:
                elems = pricing_row.find_elements(By.CSS_SELECTOR, selector)
            except Exception:
                continue
            for el in elems:
                text = el.text.strip()
                if text and len(text) > 3 and text not in facility_lines:
                    facility_lines.append(text)

    return facility_lines


def _get_discount_percent(pricing_row):
    try:
        price_cell = pricing_row.find_element(
            By.CSS_SELECTOR,
            '.hprt-table-cell-price, [data-testid="price-and-discounted-price"], .hprt-price-block',
        )
        match = re.search(r'(?:Ti[ếe]t ki[ệe]m|Gi[aả]m)\s+(\d+)%', _nfc(price_cell.text), re.IGNORECASE)
        if match:
            return match.group(1)
    except Exception:
        pass

    try:
        for badge in pricing_row.find_elements(By.CSS_SELECTOR, '.bui-badge__text'):
            text = _nfc(badge.text.strip().lower())
            if 'tiết kiệm' in text or 'ưu đãi' in text:
                match = re.search(r'(\d+)\s*%', text)
                if match:
                    return match.group(1)
    except Exception:
        pass
    return None


def _get_scarcity_text(pricing_row):
    for selector in _SCARCITY_SELECTORS:
        try:
            el = pricing_row.find_element(By.CSS_SELECTOR, selector)
            text = _nfc(el.text.strip())
            if text and ('còn' in text.lower() or 'left' in text.lower()):
                return text
        except Exception:
            continue

    for xpath_cond in _SCARCITY_XPATH_CONTAINS:
        try:
            el = pricing_row.find_element(By.XPATH, f'.//*[{xpath_cond}]')
            text = _nfc(el.text.strip())
            if text:
                return text
        except Exception:
            continue
    return None


def _extract_price(pricing_row, selectors):
    for selector in selectors:
        try:
            el = pricing_row.find_element(By.CSS_SELECTOR, selector)
            text = el.text.strip().replace('\n', ' ').replace('\xa0', ' ')
            if not text:
                continue
            match = re.search(r'([\d\.,]+)', text)
            if match:
                value = match.group(1).replace('.', '').replace(',', '')
                if value:
                    return float(value)
        except Exception:
            continue
    return None


def _extract_price_from_attr(pricing_row, selector, attr_name):
    try:
        el = pricing_row.find_element(By.CSS_SELECTOR, selector)
        raw = el.get_attribute(attr_name) or el.text
        if raw:
            match = re.search(r'([\d\.,]+)', str(raw).strip())
            if match:
                value = match.group(1).replace('.', '').replace(',', '')
                if value:
                    return float(value)
    except Exception:
        pass
    return None
