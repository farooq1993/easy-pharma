"""LX-310 par seedha (RAW ESC/P) text print. Zarurat: pip install pywin32"""

PRINTER_NAME = "EPSON LX-310 ESC/P"

ESC = b"\x1b"
INIT = ESC + b"@"                    # printer reset
NLQ = ESC + b"x\x01"                 # saaf font
CPI_12 = ESC + b"M"                  # 12 characters per inch
LINE_SPACING = ESC + b"3\x1e"        # 30/216 inch, 4 inch mein 28 lines
ONE_WAY = ESC + b"U\x01"              # ek hi disha mein print, saaf akshar
PAGE_4_INCH = ESC + b"C\x00\x04"     # page ki lambai 4 inch
FORM_FEED = b"\x0c"


def build_job(bill_text):
    lines = bill_text.replace("\r\n", "\n").rstrip("\n").split("\n")
    body = "\r\n".join(lines).encode("cp437", "replace")
    return INIT + PAGE_4_INCH + NLQ + CPI_12 + LINE_SPACING + ONE_WAY + body + b"\r\n" + FORM_FEED


def print_raw(bill_text, printer_name=PRINTER_NAME):
    import win32print

    handle = win32print.OpenPrinter(printer_name)
    try:
        win32print.StartDocPrinter(handle, 1, ("EasyPharma Bill", None, "RAW"))
        try:
            win32print.StartPagePrinter(handle)
            win32print.WritePrinter(handle, build_job(bill_text))
            win32print.EndPagePrinter(handle)
        finally:
            win32print.EndDocPrinter(handle)
    finally:
        win32print.ClosePrinter(handle)


if __name__ == "__main__":
    line = "-" * 66
    print_raw("\n".join([
        "DEMO SAHARA MEDICAL STORE",
        "DEMO CITY NAME ADDRESS",
        "                                CASH MEMO: TEST   Dt: 23/12/2026",
        line,
        "PRODUCT                      MFG    BATCH    EXP    QT     VALUE",
        line,
        "DOLO-500 TAB                        145TYU   01/28   5     34.10",
        line,
        "NET AMOUNT :      34.10",
    ]))