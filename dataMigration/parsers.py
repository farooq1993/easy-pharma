import re
import csv
import io
import logging
import time
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────
# Debug helper — always goes to stdout (Django terminal)
# ─────────────────────────────────────────────────────────────
def _dbg(msg, *args):
    formatted = msg % args if args else msg
    logger.debug(formatted)


# ============================================================
# JUNK ROW FILTER
# ============================================================

def looks_like_packing(val):
    if not val:
        return False
    val = str(val).upper().strip()
    packing_patterns = [
        r'^\d+\s*ML$',
        r'^\d+\s*TAB$',
        r'^\d+\s*TABS$',
        r'^\d+\s*CAP$',
        r'^\d+\s*CAPS$',
        r'^\d+\s*PCS$',
        r'^\d+\s*VIAL$',
        r'^\d+\s*AMP$',
        r'^\d+\s*S$',
        r"^\d+\s*'S$",
    ]
    return any(re.match(p, val) for p in packing_patterns)


def clean_legacy_control_chars(text):
    text = re.sub(r'[\x00-\x1F\x7F-\x9F]', '', text)
    text = re.sub(r' +', ' ', text)
    return text


_JUNK_PATTERNS = re.compile(
    r'^(3DPM|MICRO\s*PRO|MICROPRO|PAGE\s*NO|PRINTED\s*ON|PRINT\s*DATE'
    r'|PRODUCT\s*TYPE\s*WISE|PRODUCTS\s*TYPEWISE|PRODUCT\s*WISE'
    r'|TULJAI\s*MED|BATCH\s*WISE|STOCK\s*REPORT|MASTER\s*LIST'
    r'|EXPIRY\s*WISE|COMPANY\s*MASTER|SUPPLIER\s*MASTER'
    r'|PHARMA\s*SOFTWARE|PAGE\s*:)',
    re.IGNORECASE
)

_COLUMN_HEADERS = {
    'PRODUCT NAME', 'PRODUCT', 'PROD NAME', 'PROD.NAME',
    'ITEM NAME', 'ITEM', 'NAME', 'DRUG NAME', 'DRUG',
    'P.NAME', 'P. NAME', 'PARTICULARS',
    'MFG', 'MFG.', 'COMPANY', 'MANUFACTURER',
    'PACK', 'PACKING', 'SCHEDULE', 'SCH', 'HSN',
    'PRODUCT 1',
}


def is_junk_report_row(row: list) -> bool:
    if not row:
        return True
    row_text = ' '.join(str(c).strip() for c in row if str(c).strip())
    if not row_text:
        return True
    if re.match(r'^[-=\.\*\s_#|+]+$', row_text):
        return True
    if _JUNK_PATTERNS.search(row_text):
        return True
    first_cell = str(row[0]).strip()
    if re.match(r'^\d{1,4}$', first_cell) and len(row) == 1:
        return True
    non_empty = [str(c).strip().upper() for c in row if str(c).strip()]
    if non_empty and all(cell in _COLUMN_HEADERS for cell in non_empty):
        return True
    if first_cell.upper() in _COLUMN_HEADERS:
        return True
    return False


def clean_value(val):
    if val is None:
        return ""
    return str(val).strip()


# ============================================================
# CSV / Text → rows
# ============================================================

def parse_csv_to_rows(content, drop_first_column=False, skip_junk=True):
    start_time = time.time()
    _dbg("parse_csv_to_rows: content_len=%d chars, drop_first_col=%s, skip_junk=%s", len(content), drop_first_column, skip_junk)
    rows = []
    junk_count = 0
    
    # Delimiter detection
    delimiter = ','
    first_lines = [line for line in content.splitlines() if line.strip()][:5]
    if first_lines:
        comma_count = sum(line.count(',') for line in first_lines)
        semicolon_count = sum(line.count(';') for line in first_lines)
        tab_count = sum(line.count('\t') for line in first_lines)
        
        if semicolon_count > comma_count and semicolon_count > tab_count:
            delimiter = ';'
            _dbg("parse_csv_to_rows: detected semicolon ';' delimiter")
        elif tab_count > comma_count and tab_count > semicolon_count:
            delimiter = '\t'
            _dbg("parse_csv_to_rows: detected tab '\\t' delimiter")

    csv_reader = csv.reader(io.StringIO(content), delimiter=delimiter)
    for row in csv_reader:
        cleaned = [str(col).strip() if col is not None else "" for col in row]
        #cleaned = [str(col).strip() for col in row if str(col).strip()]
        if not cleaned:
            continue
        if skip_junk and is_junk_report_row(cleaned):
            junk_count += 1
            continue
        if drop_first_column and len(cleaned) > 1:
            cleaned = cleaned[1:]
        rows.append(cleaned)
    elapsed = time.time() - start_time
    _dbg("parse_csv_to_rows: produced %d rows in %.2fs (junk filtered: %d)", len(rows), elapsed, junk_count)
    if rows:
        _dbg("parse_csv_to_rows sample row[0]: %s", rows[0])
    if len(rows) == 0:
        _dbg("WARNING: parse_csv_to_rows returned 0 rows — check file encoding/format!")
    return rows


def parse_text_lines_to_rows(text_content, drop_first_column=False, skip_junk=True):
    start_time = time.time()
    _dbg("parse_text_lines_to_rows: content_len=%d chars, drop_first_col=%s, skip_junk=%s", len(text_content), drop_first_column, skip_junk)
    lines = text_content.strip().split('\n')
    _dbg("parse_text_lines_to_rows: total raw lines=%d", len(lines))
    rows = []
    junk_count = 0
    for line in lines:
        line_str = line.strip()
        if not line_str:
            continue
        parts = re.split(r'\t| {2,}', line_str)
        cleaned_parts = [clean_value(x) for x in parts]
        if not cleaned_parts:
            continue
        if skip_junk and is_junk_report_row(cleaned_parts):
            junk_count += 1
            continue
        if drop_first_column and len(cleaned_parts) > 0:
            cleaned_parts = cleaned_parts[1:]
        rows.append(cleaned_parts)
    elapsed = time.time() - start_time
    _dbg("parse_text_lines_to_rows: produced %d rows in %.2fs (junk filtered: %d)", len(rows), elapsed, junk_count)
    if rows:
        _dbg("parse_text_lines_to_rows sample row[0]: %s", rows[0])
    if len(rows) == 0:
        _dbg("WARNING: parse_text_lines_to_rows returned 0 rows — check file encoding/format!")
    return rows


# ============================================================
# Date / Type helpers
# ============================================================

def parse_expiry_date(date_str):
    if not date_str:
        return None
    cleaned = re.sub(r'[\s//]+', '', date_str)
    for fmt in ('%d-%m-%Y', '%d/%m/%Y', '%Y-%m-%d'):
        try:
            return datetime.strptime(cleaned, fmt).date().strftime('%Y-%m-%d')
        except ValueError:
            pass
    for fmt in ('%m-%Y', '%m/%Y', '%b-%Y', '%Y-%m'):
        try:
            dt = datetime.strptime(cleaned, fmt)
            import calendar
            last_day = calendar.monthrange(dt.year, dt.month)[1]
            return datetime(dt.year, dt.month, last_day).date().strftime('%Y-%m-%d')
        except ValueError:
            pass
    return None


def is_expiry_date_expired(expiry_value, today=None):
    """Return True if expiry_value ('YYYY-MM-DD' or date) is past its expiry month."""
    if not expiry_value:
        return False
    if isinstance(expiry_value, datetime):
        exp_date = expiry_value.date()
    elif hasattr(expiry_value, 'year') and hasattr(expiry_value, 'month') and hasattr(expiry_value, 'day'):
        exp_date = expiry_value
    else:
        try:
            exp_date = datetime.strptime(str(expiry_value).strip(), '%Y-%m-%d').date()
        except ValueError:
            return False

    from django.utils import timezone
    ref_today = today or timezone.now().date()
    if exp_date.month == 12:
        next_month_start = exp_date.replace(year=exp_date.year + 1, month=1, day=1)
    else:
        next_month_start = exp_date.replace(month=exp_date.month + 1, day=1)
    return ref_today >= next_month_start


def extract_conversion_and_type(packing_str, name_str=""):
    packing = clean_value(packing_str).upper()
    name = clean_value(name_str).upper()
    combined = f"{packing} {name}"
    conv_factor = 1
    if not packing:
        digits = re.findall(r'\d+', name)
        if digits:
            conv_factor = int(digits[0])
    digits = re.findall(r'\d+', packing)
    if digits:
        conv_factor = int(digits[0])
    if "TAB" in combined:
        prod_type = "TABLET"
    elif "CAP" in combined:
        prod_type = "CAPSULE"
    elif "DROP" in combined or "EYE" in combined or "EAR" in combined:
        prod_type = "DROP"
    elif "INJ" in combined or "AMP" in combined or "VIAL" in combined:
        prod_type = "INJECTION"
    elif "ML" in combined or "SYP" in combined or "LIQ" in combined or "SUSP" in combined:
        prod_type = "SYRUP"
    elif "CRE" in combined or "OIN" in combined or "GEL" in combined:
        prod_type = "CREAM"
    else:
        prod_type = "OTHER"
    return conv_factor, prod_type


# ============================================================
# 1. COMPANY MASTER
# ============================================================

def parse_companies(rows):

    import time
    start_time = time.time()


    companies = []

    skipped = 0

    for idx, r in enumerate(rows):

        try:

            if not r:
                continue

            r = [
                str(x).strip()
                for x in r
                if str(x).strip()
            ]

            if len(r) < 2:
                skipped += 1
                continue

            row_text = " ".join(r).upper()

            # =================================================
            # JUNK FILTER
            # =================================================

            junk_words = [
                'PRINTED ON',
                'PAGE NO',
                'MASTER LIST',
                'COMPANY NAME',
                'SHORT NAME',
                'CODE',
                '----',
                'TULJ',
                'COMP ANY'
            ]

            if any(j in row_text for j in junk_words):
                skipped += 1
                continue

            # =================================================
            # COMPANY CODE
            # =================================================

            company_code = ''

            if r[0].isdigit():

                company_code = r[0]

                company_name = r[1].strip().upper()

                short_name = (
                    r[2].strip().upper()
                    if len(r) > 2 else
                    company_name[:6]
                )

            else:

                # fallback
                company_name = r[0].strip().upper()

                short_name = (
                    r[1].strip().upper()
                    if len(r) > 1 else
                    company_name[:6]
                )

            if len(company_name) < 3:
                skipped += 1
                continue

            companies.append({
                'company_code': company_code,
                'company_name': company_name,
                'sht_name': short_name[:6],
            })

        except Exception as e:
            _dbg("Error parsing company row %d: %s", idx, str(e))

    return companies


# ============================================================
# 2. SUPPLIER MASTER
# ============================================================

def clean_nested_labels(val):
    labels = [
        "Address", "Res.Add.Line1", "Res.Add.Line2", "Res.Add.Line3",
        "Res.Add.L", "Res.Add", "Add.L", "City", "Res.Phone",
        "Phone", "Mobile", "Fax", "Contact", "Purchase Type",
        "Purchase", "Discount %", "Cr.Days",
    ]
    for label in labels:
        val = re.sub(rf'{re.escape(label)}\s*:\s*', '', val, flags=re.IGNORECASE)
    val = re.sub(r'[\\\/]+$', '', val).strip()
    return val


def is_multiline_supplier_layout(rows):
    has_name = False
    has_indicators = False
    for r in rows:
        if not r:
            continue
        row_str = " ".join([str(x) for x in r])
        if re.search(r'Name\s*:', row_str, re.IGNORECASE):
            has_name = True
        if (re.search(r'Res\.Add', row_str, re.IGNORECASE) or
                re.search(r'Purchase\s+Type', row_str, re.IGNORECASE) or
                re.search(r'Discount\s*%', row_str, re.IGNORECASE) or
                re.search(r'Cr\.Days', row_str, re.IGNORECASE)):
            has_indicators = True
        if has_name and has_indicators:
            return True
    return False


def parse_supplier_block(block):
    supplier = {'name': '', 'phone': '', 'address': '', 'email': '', 'gst': '', 'dl': ''}
    address_parts = []
    for row in block:
        for cell in row:
            text = str(cell).strip()
            if not text:
                continue
            upper = text.upper()
            if upper.startswith('NAME'):
                match = re.search(r'Name\s*:\s*(?:\[[^\]]+\])?\s*(.*)', text, re.IGNORECASE)
                if match:
                    supplier['name'] = match.group(1).strip().upper()
                continue
            elif upper.startswith('ADDRESS'):
                addr = re.sub(r'Address\s*:', '', text, flags=re.IGNORECASE).strip()
                if addr:
                    address_parts.append(addr)
                continue
            elif upper.startswith('CITY'):
                city = re.sub(r'City\s*:', '', text, flags=re.IGNORECASE).strip()
                if city:
                    address_parts.append(city)
                continue
            elif upper.startswith('PHONE'):
                phone = re.sub(r'Phone\s*:', '', text, flags=re.IGNORECASE)
                phone = re.sub(r'[^\d]', '', phone)
                if phone:
                    supplier['phone'] = phone
                continue
            elif 'EMAIL' in upper:
                supplier['email'] = text.split(':')[-1].strip()
                continue
            elif 'GST' in upper:
                supplier['gst'] = text.split(':')[-1].strip().upper()
                continue
            elif 'DL' in upper:
                dl = text.split(':')[-1].strip()
                supplier['dl'] = dl.upper()
                continue
    supplier['address'] = ", ".join([x for x in address_parts if x])
    if not supplier['phone']:
        supplier['phone'] = '0000000000'
    return supplier


def parse_suppliers_from_rows_multiline(rows):
    start_time = time.time()
    _dbg("parse_suppliers_from_rows_multiline: starting with %d rows", len(rows))
    blocks = []
    current_block = []
    for r in rows:
        row_str = " ".join([str(x) for x in r]).strip()
        if not row_str:
            continue
        is_new_supplier = any(
            re.match(r'^Name\s*:', str(cell).strip(), re.IGNORECASE)
            for cell in r
        )
        if is_new_supplier:
            if current_block:
                blocks.append(current_block)
            current_block = [r]
        elif current_block:
            current_block.append(r)
    if current_block:
        blocks.append(current_block)

    _dbg("parse_suppliers_from_rows_multiline: found %d blocks", len(blocks))
    suppliers = []
    for block in blocks:
        if any(re.match(r'^Name\s*:', str(cell).strip(), re.IGNORECASE) for cell in block[0]):
            supplier = parse_supplier_block(block)
            if supplier['name']:
                suppliers.append(supplier)
            else:
                _dbg("  Supplier block had no name — skipped. Block row[0]: %s", block[0])

    elapsed = time.time() - start_time
    _dbg("parse_suppliers_from_rows_multiline: parsed %d suppliers in %.2fs", len(suppliers), elapsed)
    return suppliers


def parse_suppliers_from_text(text_content):
    start_time = time.time()
    _dbg("parse_suppliers_from_text: content_len=%d chars", len(text_content))
    suppliers = []
    current = None
    lines = text_content.splitlines()
    _dbg("parse_suppliers_from_text: total lines=%d", len(lines))

    for raw_line in lines:
        line = str(raw_line).strip()
        if not line:
            continue
        line = line.strip(',')
        upper = line.upper()

        if re.search(r'NAME\s*:', upper):
            if current and current.get('name'):
                suppliers.append(current)
                _dbg("  Supplier found: %s", current['name'])
            elif current and not current.get('name'):
                _dbg("  WARNING: supplier block had no name — skipped. Line was: %r", line)
            current = {'name': '', 'phone': '0000000000', 'address': '', 'email': '', 'gst': '', 'dl': ''}
            match = re.search(r'NAME\s*:\s*(?:\[[^\]]+\])?\s*(.*)', line, re.IGNORECASE)
            if match:
                current['name'] = match.group(1).replace(',', '').strip().upper()
            continue

        if re.search(r'ADDRESS\s*:', upper):
            if current:
                match = re.search(r'ADDRESS\s*:\s*(.*)', line, re.IGNORECASE)
                if match:
                    current['address'] = match.group(1).split('Res.Add')[0].replace('"', '').strip(' ,')
            continue

        if re.search(r'CITY\s*:', upper):
            if current:
                match = re.search(r'CITY\s*:\s*(.*)', line, re.IGNORECASE)
                if match:
                    city = match.group(1).split(',')[0].strip()
                    if city and city != '-':
                        current['address'] = (current['address'] + f", {city}") if current['address'] else city
            continue

        if re.search(r'PHONE\s*:', upper):
            if current:
                nums = re.findall(r'\d{10}', line)
                if nums:
                    current['phone'] = nums[0]
            continue

        if 'GST' in upper and current:
            nums = re.findall(r'[0-9A-Z]{15}', upper)
            if nums:
                current['gst'] = nums[0]

        if 'DL' in upper and current:
            dl = line.split(':')[-1].strip()
            if dl and dl != '-':
                current['dl'] = dl

    # flush last
    if current and current.get('name'):
        suppliers.append(current)
        _dbg("  Supplier found (last): %s", current['name'])

    elapsed = time.time() - start_time
    _dbg("parse_suppliers_from_text: parsed %d suppliers in %.2fs", len(suppliers), elapsed)
    if len(suppliers) == 0:
        _dbg("WARNING: parse_suppliers_from_text returned 0 suppliers!")
        _dbg("  Check: does your supplier file contain lines like 'Name : SUPPLIER NAME'?")
    return suppliers


def map_supplier_headers(header_row):
    """
    Given a list of strings representing the header row,
    returns a dictionary mapping field name to index.
    """
    mapping = {}
    for i, cell in enumerate(header_row):
        val = str(cell).strip().lower()
        if not val:
            continue
        # Check Name
        if val in ['firm name', 'firm', 'supplier name', 'supplier', 'name', 'vendor name', 'vendor', 'party name', 'party', 'supplier_name']:
            if 'name' not in mapping:
                mapping['name'] = i
        # Check City
        elif val in ['city', 'district', 'state', 'location']:
            if 'city' not in mapping:
                mapping['city'] = i
        # Check Address
        elif 'address' in val or val in ['add', 'addr', 'add.l', 'res.add']:
            if 'address' not in mapping:
                mapping['address'] = i
        # Check Phone
        elif val in ['phone', 'mobile', 'contact', 'tel', 'telephone', 'mobile no', 'phone no', 'mobile number', 'phone number']:
            if 'phone' not in mapping:
                mapping['phone'] = i
        # Check GST
        elif 'gst' in val or val in ['gstin', 'gst number', 'gst_number']:
            if 'gst' not in mapping:
                mapping['gst'] = i
        # Check DL
        elif 'dl' in val or val in ['d.l.', 'dl number', 'dl_number', 'drug license', 'licence', 'license']:
            if 'dl' not in mapping:
                mapping['dl'] = i
        # Check Email
        elif 'email' in val or val in ['e-mail', 'mail']:
            if 'email' not in mapping:
                mapping['email'] = i
    return mapping


def parse_suppliers_from_rows(rows):
    start_time = time.time()
    _dbg("parse_suppliers_from_rows: %d rows, detecting layout...", len(rows))
    if is_multiline_supplier_layout(rows):
        _dbg("parse_suppliers_from_rows: detected MULTILINE layout")
        result = parse_suppliers_from_rows_multiline(rows)
    else:
        _dbg("parse_suppliers_from_rows: detected TABULAR layout")
        
        has_header = False
        mapping = {}
        if len(rows) > 0:
            mapping = map_supplier_headers(rows[0])
            if 'name' in mapping or len(mapping) >= 2:
                has_header = True
                _dbg("parse_suppliers_from_rows: detected header: %s", mapping)

        suppliers = []
        start_row = 1 if has_header else 0

        for r in rows[start_row:]:
            if len(r) < 1:
                continue
            
            # Skip header row if it wasn't flagged by has_header but contains header terms
            if not has_header and str(r[0]).upper() in ["NAME", "SUPPLIER", "SUPPLIER NAME", "CODE", "FIRM NAME", "FIRM"]:
                continue

            supplier = {'name': '', 'code': '', 'phone': '', 'address': '', 'email': '', 'gst': '', 'dl': ''}

            if has_header:
                supplier['name'] = r[mapping['name']].strip().upper() if 'name' in mapping and len(r) > mapping['name'] else ''
                
                # Combine Address and City
                city = r[mapping['city']].strip() if 'city' in mapping and len(r) > mapping['city'] else ''
                addr = r[mapping['address']].strip() if 'address' in mapping and len(r) > mapping['address'] else ''
                if city:
                    if addr:
                        if city.lower() not in addr.lower():
                            supplier['address'] = f"{addr}, {city}"
                        else:
                            supplier['address'] = addr
                    else:
                        supplier['address'] = city
                else:
                    supplier['address'] = addr

                if 'phone' in mapping and len(r) > mapping['phone']:
                    supplier['phone'] = re.sub(r'[^\d]+', '', r[mapping['phone']])
                
                if 'email' in mapping and len(r) > mapping['email']:
                    supplier['email'] = r[mapping['email']].strip()
                
                if 'gst' in mapping and len(r) > mapping['gst']:
                    supplier['gst'] = r[mapping['gst']].strip().upper()
                
                if 'dl' in mapping and len(r) > mapping['dl']:
                    supplier['dl'] = r[mapping['dl']].strip().upper()
            else:
                # Fallback to index-based mapping
                if len(r) == 1:
                    supplier['name'] = r[0].upper()
                elif len(r) == 2:
                    supplier['name'] = r[0].upper()
                    supplier['phone'] = re.sub(r'[^\d]+', '', r[1])
                elif len(r) == 3:
                    # Smart guess for 3 columns without header (e.g. Name, City, Address)
                    phone_candidate = re.sub(r'[^\d]+', '', r[1])
                    if phone_candidate and len(phone_candidate) >= 8:
                        supplier['name'] = r[0].upper()
                        supplier['phone'] = phone_candidate
                        supplier['address'] = r[2]
                    else:
                        supplier['name'] = r[0].upper()
                        supplier['phone'] = '0000000000'
                        parts = [x.strip() for x in r[1:] if x.strip()]
                        supplier['address'] = ", ".join(parts)
                else:
                    supplier['name'] = r[0].upper()
                    supplier['phone'] = re.sub(r'[^\d]+', '', r[1])
                    supplier['address'] = r[2]
                    supplier['email'] = r[3] if len(r) > 3 else ""
                    supplier['gst'] = r[4].upper() if len(r) > 4 else ""
                    supplier['dl'] = r[5].upper() if len(r) > 5 else ""

            if supplier['name']:
                if not supplier['phone']:
                    supplier['phone'] = '0000000000'
                suppliers.append(supplier)
        result = suppliers

    elapsed = time.time() - start_time
    _dbg("parse_suppliers_from_rows: parsed %d suppliers in %.2fs", len(result), elapsed)
    return result


# ============================================================
# 3. PRODUCT MASTER
# ============================================================

def parse_products_fast(rows):
    """
    Single-threaded product parser — the correct path for workers.
    The old ThreadPoolExecutor version (parse_products) is kept below
    for reference only; the GIL makes it useless for CPU-bound parsing.
    """
    start_time = time.time()
    _dbg("parse_products_fast: starting with %d rows", len(rows))
    if not rows:
        _dbg("WARNING: parse_products_fast received 0 rows!")
        return []

    products = []
    junk_skipped = 0
    short_skipped = 0
    packing_as_name_skipped = 0

    for idx, r in enumerate(rows):
        if idx % 10000 == 0 and idx > 0:
            _dbg("  parse_products_fast: %d / %d rows processed, %d accepted so far",
                 idx, len(rows), len(products))
        try:
            if len(r) < 1:
                continue
            if is_junk_report_row(r):
                junk_skipped += 1
                continue

            cleaned = [str(x).strip() for x in r if str(x).strip()]
            if not cleaned:
                continue

            product_name = ""
            packing = ""
            company = ""
            drug_content = ""

            if len(cleaned) >= 2 and looks_like_packing(cleaned[1]):
                product_name = cleaned[0]
                packing = cleaned[1]
                if len(cleaned) > 2:
                    company = cleaned[2]
                if len(cleaned) > 3:
                    drug_content = cleaned[3]
            elif looks_like_packing(cleaned[0]):
                packing_as_name_skipped += 1
                continue
            else:
                product_name = cleaned[0]
                if len(cleaned) > 1:
                    packing = cleaned[1]
                if len(cleaned) > 2:
                    company = cleaned[2]
                if len(cleaned) > 3:
                    drug_content = cleaned[3]

            product_name = product_name.upper().strip()
            if len(product_name) < 3 or looks_like_packing(product_name):
                short_skipped += 1
                continue

            conv_factor, prod_type = extract_conversion_and_type(packing, product_name)
            products.append({
                'product_name': product_name,
                'product_packing': packing.upper(),
                'company_name': company.upper(),
                'drug_content': drug_content.strip(),
                'hsn_code': '3004',
                'conversion_factor': conv_factor,
                'product_type': prod_type,
            })
        except Exception:
            continue

    elapsed = time.time() - start_time
    _dbg("parse_products_fast: DONE — accepted=%d, junk=%d, short=%d, packing_as_name=%d, time=%.2fs",
         len(products), junk_skipped, short_skipped, packing_as_name_skipped, elapsed)
    if products:
        _dbg("parse_products_fast sample: %s", products[0])
    if len(products) == 0:
        _dbg("WARNING: parse_products_fast produced 0 products!")
        _dbg("  Junk filter rejected %d rows. Short-name filter rejected %d rows.", junk_skipped, short_skipped)
        _dbg("  First 3 input rows were: %s", rows[:3])
    return products


def parse_product_master_text(text_content):
    start_time = time.time()
    _dbg("parse_product_master_text: content_len=%d chars", len(text_content))
    products = []
    lines = text_content.splitlines()
    _dbg("parse_product_master_text: total lines=%d", len(lines))
    skipped_junk = 0
    skipped_short = 0

    for idx, line in enumerate(lines):
        line = clean_legacy_control_chars(line).strip()
        if not line:
            continue
        upper_line = line.upper()
        if any(x in upper_line for x in [
            'PRINTED ON', 'PAGE NO', 'PRODUCT NAME', 'PACKING',
            'MFG', 'PRODUCT TYPE', '---', '===='
        ]):
            skipped_junk += 1
            continue
        if re.match(r'^[-=\.\*\s_#|+]+$', line):
            skipped_junk += 1
            continue
        parts = re.split(r'\s+', line)
        if len(parts) < 2:
            skipped_short += 1
            continue
        company = parts[-1].strip()
        packing = parts[-2].strip()
        product_name = " ".join(parts[:-2]).strip()
        if not product_name or looks_like_packing(product_name) or len(product_name) < 3:
            skipped_short += 1
            continue
        product_name = re.sub(r'^\d+\s+', '', product_name)
        conv_factor, prod_type = extract_conversion_and_type(packing, product_name)
        products.append({
            'product_name': product_name.upper(),
            'product_packing': packing.upper(),
            'company_name': company.upper(),
            'hsn_code': '3004',
            'conversion_factor': conv_factor,
            'product_type': prod_type,
        })

    elapsed = time.time() - start_time
    _dbg("parse_product_master_text: accepted=%d, junk=%d, short=%d, time=%.2fs",
         len(products), skipped_junk, skipped_short, elapsed)
    if products:
        _dbg("parse_product_master_text sample: %s", products[0])
    if len(products) == 0:
        _dbg("WARNING: parse_product_master_text produced 0 products!")
        _dbg("  Expected format per line: PRODUCT_NAME PACKING COMPANY")
    return products


# ============================================================
# 3b. PRODUCT SEED CSV (structured catalog format)
#     Columns: brand_name, manufacturer, dosage_form, pack_size,
#              pack_unit, primary_ingredient, active_ingredients
# ============================================================

def parse_product_seed_csv(content):
  
    import ast
    start_time = time.time()
    _dbg("parse_product_seed_csv: content_len=%d chars", len(content))
    _dbg("=" * 80)
    _dbg("CONTENT FIRST 500 CHARS:")
    _dbg(content[:500])

    
    products = []
    skipped = 0

    # Auto-detect delimiter: check first line for tabs vs commas
    first_line = content.split('\n')[0] if content else ''
    delimiter = '\t' if first_line.count('\t') >= 3 else ','
    _dbg("parse_product_seed_csv: detected delimiter=%r (tabs=%d, commas=%d)",
         delimiter, first_line.count('\t'), first_line.count(','))

    reader = csv.DictReader(io.StringIO(content), delimiter=delimiter)

    _dbg("FIELDNAMES RAW=%s", reader.fieldnames)

    # BOM cleanup
    if reader.fieldnames:
        reader.fieldnames = [
            str(f).replace('\ufeff', '').strip()
            for f in reader.fieldnames
        ]
    _dbg("FIELDNAMES CLEAN=%s", reader.fieldnames)

    # Normalise header names (strip whitespace)
    fieldnames = [f.strip() for f in (reader.fieldnames or [])]
    _dbg("parse_product_seed_csv: detected columns=%s", fieldnames)

    for idx, raw_row in enumerate(reader):
        if idx < 5:
            _dbg("RAW ROW %d = %s", idx, raw_row)

        row = {
            str(k).replace('\ufeff', '').strip():
            (v or '').strip()
            for k, v in raw_row.items()
            if k
        }

        if idx < 5:
            _dbg("NORMALIZED ROW %d = %s", idx, row)
        try:
            row = {k.strip(): (v or '').strip() for k, v in raw_row.items() if k}

            brand_name      = row.get('brand_name', '').upper().strip()
            manufacturer    = row.get('manufacturer', '').strip()
            dosage_form     = row.get('dosage_form', '').upper().strip()
            pack_size       = row.get('pack_size', '').strip()
            pack_unit       = row.get('pack_unit', '').strip()
            primary_ingr    = row.get('primary_ingredient', '').strip()
            active_raw      = row.get('active_ingredients', '[]').strip()
            hsn_code        =  row.get('hsn_code', '').strip()
            product_tax     = row.get('product_tax', '').strip()
            schedule        = row.get('schedule', '').strip()
            if not brand_name or len(brand_name) < 2:
                skipped += 1
                continue


            # Parse active_ingredients safely
            active_ingredients = []
            if active_raw and active_raw not in ('', '[]', 'None'):
                try:
                    parsed = ast.literal_eval(active_raw)
                    if isinstance(parsed, list):
                        active_ingredients = [
                            {
                                'name': str(item.get('name', '')).strip(),
                                'strength': str(item.get('strength', '') or '').strip(),
                                'full_description': str(item.get('full_description', '') or '').strip(),
                            }
                            for item in parsed
                            if isinstance(item, dict) and item.get('name')
                        ]
                except Exception as parse_err:
                    _dbg("  Row %d: active_ingredients parse error: %s", idx, parse_err)

            # drug_content: join all active ingredient names
            drug_content = primary_ingr
            if not drug_content and active_ingredients:
                drug_content = ', '.join(i['name'] for i in active_ingredients)
            
            product_type = dosage_form.upper().strip()
            pack_unit_upper = (pack_unit or '').upper().strip()

            if not product_type:
                product_type = "OTHER"

            # Conversion factor from pack_size
            try:
                pack_qty = int(float(pack_size))
            except (ValueError, TypeError):
                pack_qty = 1

            packing = ''
            conv_factor = 1

            # Tablets / Capsules
            if product_type in ['TABLET', 'CAPSULE'] and pack_unit_upper == 'STRIP':
                packing = f"{pack_qty}X10"
                conv_factor = pack_qty

            # Suspensions / Syrups
            elif product_type in ['SUSPENSION', 'SYRUP']:
                packing = f"{pack_qty} ML"
                conv_factor = 1

            # Injections
            elif product_type == 'INJECTION':
                if pack_unit_upper == 'ML':
                    packing = f"{pack_qty} ML"
                else:
                    packing = f"{pack_qty} {pack_unit_upper}"
                conv_factor = 1

            # Gel / Cream / Ointment
            elif product_type in ['GEL', 'CREAM', 'OINTMENT']:
                packing = f"{pack_qty} GM"
                conv_factor = 1

            # Default
            else:
                packing = f"{pack_qty} {pack_unit_upper}".strip()
                conv_factor = 1
                
            products.append({
                'product_name':   brand_name,
                'product_packing':   packing,
                'company_name':   manufacturer.upper(),
                'drug_content': drug_content,
                'primary_ingredient': primary_ingr,
                'hsn_code': hsn_code,
                'schedule': schedule,
                'product_tax': product_tax,
                'conversion_factor':  conv_factor,
                'product_type':    product_type,
            })
            _dbg("Sample parsed row: %s", products[0])
        except Exception as e:
            _dbg("parse_product_seed_csv ERROR row=%d err=%s", idx, e)
            skipped += 1

    elapsed = time.time() - start_time
    _dbg("parse_product_seed_csv: accepted=%d, skipped=%d, time=%.2fs",
         len(products), skipped, elapsed)
    if products:
        _dbg("parse_product_seed_csv sample: %s", products[0])
    return products


# ── Threaded version kept for reference — NOT used by workers.py ─────────────
MAX_WORKERS = 10
CHUNK_SIZE = 5000


def process_product_chunk(chunk_rows):
    chunk_products = []
    for r in chunk_rows:
        try:
            if len(r) < 1 or is_junk_report_row(r):
                continue
            cleaned = [str(x).strip() for x in r if str(x).strip()]
            if not cleaned:
                continue
            product_name = packing = company = ""
            if len(cleaned) >= 2 and looks_like_packing(cleaned[1]):
                product_name, packing = cleaned[0], cleaned[1]
                if len(cleaned) > 2:
                    company = cleaned[2]
            elif looks_like_packing(cleaned[0]):
                continue
            else:
                product_name = cleaned[0]
                if len(cleaned) > 1:
                    packing = cleaned[1]
                if len(cleaned) > 2:
                    company = cleaned[2]
            product_name = product_name.upper().strip()
            if len(product_name) < 3 or looks_like_packing(product_name):
                continue
            conv_factor, prod_type = extract_conversion_and_type(packing, product_name)
            chunk_products.append({
                'product_name': product_name,
                'product_packing': packing,
                'company_name': company.upper(),
                'hsn_code': '3004',
                'conversion_factor': conv_factor,
                'product_type': prod_type,
            })
        except Exception as e:
            logger.warning("Row Error in process_product_chunk: %s", e)
    return chunk_products


def chunkify(data, chunk_size):
    for i in range(0, len(data), chunk_size):
        yield data[i:i + chunk_size]


def parse_products(rows):
    """
    DEPRECATED — ThreadPoolExecutor gives no speedup for CPU-bound
    Python code due to the GIL. Use parse_products_fast() instead.
    This function is kept only so old imports don't break.
    """
    _dbg("WARNING: parse_products (threaded) called — use parse_products_fast() instead!")
    return parse_products_fast(rows)


# ============================================================
# 4. STOCK & BATCHES
# ============================================================
import re
import time

# _dbg, parse_expiry_date aur extract_conversion_and_type
# aapke module me pehle se hone chahiye.

JUNK_RE = re.compile(
    r"PRODUCT NAME|\bP\.CODE\b|TULJAI MEDICALS|PRODUCTS TYPEWISE|"
    r"\bCLOSE\b(?!-)|\bPAGE\s*(?:NO\b|[:.]|\d)|PROD\.TYPE|-----"
)
TYPE_RE = re.compile(r"PROD\.TYPE\s*:\s*\[?\]?([^\[\]:]+)")
NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


def _cell(value):
    """Cell ko saaf string banao (None/NaN -> "", 1234.0 -> "1234")."""
    if value is None or value != value:  # NaN apne barabar nahi hota
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _number(value):
    """'Rs.1,250.50' -> 1250.5 ; number na mile to 0."""
    m = NUMBER_RE.search(str(value).replace(",", ""))
    return float(m.group()) if m else 0.0


def _company(value):
    """'12 CIPLA LTD 3' -> 'CIPLA LTD' ; sirf number ho to ""."""
    value = re.sub(r"^\d+\s+", "", value.strip())
    value = re.sub(r"\s+\d+$", "", value)
    return value.upper() if re.search(r"[A-Za-z]", value) else ""


def parse_stock_batches(rows):
    start_time = time.time()
    _dbg("parse_stock_batches: starting with %d rows", len(rows))

    if not rows:
        _dbg("WARNING: parse_stock_batches received 0 rows!")
        return []

    batches = []
    code = name = company = ""
    section_type = None  # None = PROD.TYPE abhi tak nahi mila
    skipped = {"no_batch": 0, "too_short": 0, "junk": 0, "unknown": 0, "error": 0}

    for idx, raw in enumerate(rows):
        try:
            r = [_cell(x) for x in raw]

            if idx < 5:
                _dbg("NORMALIZED STOCK ROW %d = %s", idx, r)

            if len(r) < 2:
                skipped["too_short"] += 1
                continue

            row_text = " ".join(r).upper()

            if JUNK_RE.search(row_text):
                skipped["junk"] += 1
                m = TYPE_RE.search(row_text)
                if m:
                    section_type = m.group(1).strip()
                continue

            cells = r + [""] * max(0, 7 - len(r))

            # Expiry se pehle MRP aur batch hote hain, isliye column 2 se dhundo
            exp = next(
                (i for i in range(2, len(cells))
                 if cells[i] and parse_expiry_date(cells[i]) is not None),
                None,
            )

            if exp is None:
                # Product heading: "101 | NAME" ya "101 NAME"
                joined = re.match(r"^(\d+)\s+(.+)", cells[0])
                if cells[0].isdigit() and cells[1]:
                    code, name, company = cells[0], cells[1].upper(), ""
                elif joined and not any(cells[1:]):
                    code, name, company = joined[1], joined[2].upper(), ""
                else:
                    skipped["no_batch"] += 1
                    _dbg("SKIPPED row=%d (expiry nahi mili) %s", idx, r)
                continue

            first = cells[0]

            # Har format me: MRP, BATCH, EXPIRY, QTY lagataar hote hain
            mrp_str, batch_no, expiry_str = cells[exp - 2:exp + 1]
            qty_str = cells[exp + 1] if exp + 1 < len(cells) else ""
            # Padding se pehle wali row (r) ka aakhri cell
            row_company = _company(r[-1]) if len(r) - 1 > exp + 1 else ""

            if exp == 5 and len(cells) >= 9 and first.replace(".", "", 1).isdigit():
                # Alag-alag column wala format
                code, name = first, cells[1].upper()
                company = row_company or company
            elif exp == 3 and first:
                # Nayi product row: "101 NAME", MRP, BATCH, EXP, QTY
                m = re.match(r"^(\d+)\s+(.*)", first)
                code, name = (m[1], m[2].upper()) if m else ("", first.upper())
                company = row_company
            elif exp in (2, 4) or not first:
                # Usi product ka agla batch
                company = row_company or company
            else:
                skipped["unknown"] += 1
                _dbg("UNKNOWN LAYOUT row=%d %s", idx, r)
                continue

            if not name or not batch_no:
                skipped["no_batch"] += 1
                _dbg("SKIPPED row=%d (name/batch khali) %s", idx, r)
                continue

            # Strength ke digits se conversion factor mat nikalo
            _, derived_type = extract_conversion_and_type("", name)

            batches.append({
                "product_code": code,
                "product_name": name,
                "product_type": section_type or derived_type,
                "conversion_factor": 1,
                "mrp": max(0.0, _number(mrp_str)),
                "batch_number": batch_no.upper(),
                "expiry_date": parse_expiry_date(expiry_str),
                "quantity": max(0, int(_number(qty_str))),
                "company_name": company,
            })

        except Exception as e:
            skipped["error"] += 1
            _dbg("parse_stock_batches ERROR row=%d err=%s row=%s", idx, e, raw)

    _dbg(
        "parse_stock_batches DONE: accepted=%d skipped=%s time=%.2fs",
        len(batches), skipped, time.time() - start_time,
    )

    if batches:
        _dbg("Sample parsed batch: %s", batches[0])
    else:
        _dbg("WARNING: No stock batches parsed!")
        _dbg("First 3 rows: %s", rows[:3])

    return batches

""" old code for reference, not used anymore due to GIL issues with threading"""
# def parse_stock_batches(rows):
#     start_time = time.time()

#     _dbg("parse_stock_batches: starting with %d rows", len(rows))

#     if not rows:
#         _dbg("WARNING: parse_stock_batches received 0 rows!")
#         return []

#     batches = []

#     current_product_code = ""
#     current_product_name = ""
#     current_company = ""
#     current_type = "TABLET"

#     skipped_no_batch = 0
#     skipped_too_short = 0
#     skipped_junk = 0

#     for idx, r in enumerate(rows):
#         try:
#             # NORMALIZE ROW
#             r = [
#                 str(x).strip() if x is not None else ""
#                 for x in r
#             ]

#             if idx < 5:
#                 _dbg("NORMALIZED STOCK ROW %d = %s", idx, r)

#             if len(r) < 2:
#                 skipped_too_short += 1
#                 continue

#             row_text = " ".join(r).upper()

#             # SKIP JUNK ROWS
#             junk_words = [
#                 "PRODUCT NAME",
#                 "P.CODE",
#                 "TULJAI MEDICALS",
#                 "PRODUCTS TYPEWISE",
#                 "CLOSE",
#                 "PAGE",
#                 "PROD.TYPE",
#                 "-----",
#             ]

#             if any(x in row_text for x in junk_words):
#                 skipped_junk += 1

#                 type_match = re.search(
#                     r'PROD\.TYPE\s*:\s*\[?\]?([^\[\]\:]+)',
#                     row_text,
#                     re.IGNORECASE
#                 )

#                 if type_match:
#                     current_type = type_match.group(1).strip().upper()

#                 continue

#             # PAD ROW
#             row_cells = r + [""] * max(0, 7 - len(r))

#             # FIND EXPIRY COLUMN
#             expiry_idx = -1

#             for col_idx, value in enumerate(row_cells):
#                 if parse_expiry_date(value) is not None:
#                     expiry_idx = col_idx
#                     break

#             if expiry_idx == -1:
#                 first_col = row_cells[0].strip()

#                 if first_col.isdigit():
#                     current_product_code = first_col
#                     current_product_name = row_cells[1].strip().upper()

#                 skipped_no_batch += 1
#                 continue

#             # DETECT ROW FORMAT
#             if (
#                 expiry_idx == 5
#                 and len(row_cells) >= 9
#                 and row_cells[0].strip().replace(".", "", 1).isdigit()
#             ):
#                 is_shifted = None

#             elif row_cells[0].strip() == "" and current_product_name:
#                 is_shifted = True

#             elif expiry_idx in [2, 4]:
#                 is_shifted = True

#             elif expiry_idx == 3:
#                 is_shifted = False

#             else:
#                 first_col = row_cells[0].strip()
#                 is_shifted = (
#                     first_col.replace(".", "", 1).isdigit()
#                     and expiry_idx == 2
#                 )

#             # SEPARATE-COLUMN FORMAT
#             if is_shifted is None:
#                 p_code = row_cells[0].strip()
#                 p_name = row_cells[1].strip().upper()

#                 mrp_str = row_cells[3]
#                 batch_no = row_cells[4]
#                 expiry_str = row_cells[5]
#                 qty_str = row_cells[6]

#                 company = row_cells[-1]

#                 current_product_code = p_code
#                 current_product_name = p_name
#                 current_company = company or current_company

#             # SHIFTED / CONTINUATION ROW
#             elif is_shifted:
#                 p_code = current_product_code
#                 p_name = current_product_name

#                 if expiry_idx == 5 and row_cells[0].strip() == "":
#                     mrp_str = row_cells[3]
#                     batch_no = row_cells[4]
#                     expiry_str = row_cells[5]
#                     qty_str = row_cells[6]
#                 else:
#                     mrp_str = row_cells[0]
#                     batch_no = row_cells[1]
#                     expiry_str = row_cells[2]
#                     qty_str = row_cells[3]

#                 company = row_cells[-1] or current_company

#             # NEW PRODUCT ROW
#             else:
#                 col_0 = row_cells[0].strip()
#                 code_name_match = re.match(r'^(\d+)\s+(.*)', col_0)

#                 if code_name_match:
#                     p_code = code_name_match.group(1)
#                     p_name = code_name_match.group(2).strip().upper()
#                 else:
#                     p_name = col_0.upper()
#                     p_code = ""

#                 mrp_str = row_cells[1]
#                 batch_no = row_cells[2]
#                 expiry_str = row_cells[3]
#                 qty_str = row_cells[4]

#                 company = row_cells[-1]

#                 current_product_code = p_code
#                 current_product_name = p_name
#                 current_company = company or current_company

#             # CLEAN COMPANY
#             company = company.strip() if company else ""

#             if company:
#                 m = re.match(r'^\d+\s+(.*)', company)
#                 if m:
#                     company = m.group(1).strip()
#                 company = re.sub(r'\d+$', '', company).strip()

#             # PARSE MRP
#             try:
#                 mrp = (
#                     float(re.sub(r'[^\d.]', '', str(mrp_str)))
#                     if mrp_str else 0.0
#                 )
#             except (ValueError, TypeError):
#                 mrp = 0.0

#             # PARSE QUANTITY
#             try:
#                 qty = max(
#                     0,
#                     int(float(str(qty_str).replace(",", "").strip()))
#                 )
#             except (ValueError, TypeError):
#                 qty = 0

#             # PARSE EXPIRY
#             expiry = parse_expiry_date(expiry_str)

#             # VALIDATION
#             if not p_name or not batch_no:
#                 skipped_no_batch += 1
#                 continue

#             # Stock report does not reliably provide product packing.
#             # Do not infer conversion factor from strength digits in product name.
#             _, derived_type = extract_conversion_and_type("", p_name)
#             conv_factor = 1

#             batches.append({
#                 "product_code": p_code,
#                 "product_name": p_name,
#                 "product_type": (
#                     current_type
#                     if current_type != "TABLET"
#                     else derived_type
#                 ),
#                 "conversion_factor": conv_factor,
#                 "mrp": mrp,
#                 "batch_number": batch_no.upper().strip(),
#                 "expiry_date": expiry,
#                 "quantity": qty,
#                 "company_name": (
#                     company.upper()
#                     if company
#                     else current_company.upper()
#                 ),
#             })

#         except Exception as e:
#             _dbg(
#                 "parse_stock_batches ERROR row=%d err=%s row=%s",
#                 idx,
#                 e,
#                 r
#             )

#     elapsed = time.time() - start_time

#     _dbg(
#         "parse_stock_batches DONE: accepted=%d, "
#         "skipped_no_batch=%d, skipped_too_short=%d, "
#         "skipped_junk=%d, time=%.2fs",
#         len(batches),
#         skipped_no_batch,
#         skipped_too_short,
#         skipped_junk,
#         elapsed
#     )

#     if batches:
#         _dbg("Sample parsed batch: %s", batches[0])
#     else:
#         _dbg("WARNING: No stock batches parsed!")
#         _dbg("First 3 rows: %s", rows[:3])

#     return batches
