"""LX-310 par seedha (RAW ESC/P) text print. Zarurat: pip install pywin32"""

PRINTER_NAME = "EPSON LX-310 ESC/P"

ESC = b"\x1b"
INIT = ESC + b"@"                    # printer reset
NLQ = ESC + b"x\x01"                 # saaf font
ONE_WAY = ESC + b"U\x01"              # ek hi disha mein print
PLAIN = ESC + b"F" + ESC + b"H"       # bold aur double-strike band
CPI_10 = ESC + b"P"                  # 10 characters per inch
LINE_SPACING = ESC + b"3\x1e"        # 30/216 inch, 4 inch mein 28 lines
PAGE_4_INCH = ESC + b"C\x00\x04"     # page ki lambai 4 inch
FORM_FEED = b"\x0c"
LEFT_MARGIN = ESC + b"l\x00"          # right shift: 0 akshar (kam/zyada kar sakte hain)


def build_job(bill_text):
    lines = bill_text.replace("\r\n", "\n").rstrip("\n").split("\n")
    body = "\r\n".join(lines).encode("cp437", "replace")
    return INIT + PAGE_4_INCH + CPI_10 + LINE_SPACING + NLQ + ONE_WAY + LEFT_MARGIN + body + b"\r\n" + FORM_FEED


def find_printer():
    """PC par LX-310 jis bhi naam se ho, use dhundo."""
    import win32print

    for printer in win32print.EnumPrinters(2 | 4):  # local + network
        if "LX-310" in printer[2].upper():
            return printer[2]
    return PRINTER_NAME


def print_raw(bill_text, printer_name=None):
    import win32print

    printer_name = printer_name or find_printer()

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
    line = " " + "-" * 49

    def row(name, mfg, batch, exp, qty, value):
        return f"  {name:<16}{mfg:<6}{batch:<10}{exp:<5}{qty:>3}{value:>8}"

    print_raw("\n".join([
        "              DEMO SAHARA MEDICAL STORE",
        "",
        "                DEMO CITY NAME ADDRESS",
        " DL: NA  Ph: NA",
        "         CASH MEMO: INV-2-26-27-0001  Dt: 23/12/2026",
        line,
        " Pt  : SAMMENA SHAIKH",
        " Ref. Doctor: DR RAM ASOLE SIR",
        line,
        row("PRODUCT", "MFG", "BATCH", "EXP", "QT", "VALUE"),
        line,
        row("CLAMIN INJ 600", "-", "1355067", "08/27", 1, "258.90"),
        row("DOLO-500 TAB", "", "145TYU", "01/28", 5, "34.10"),
        row("TAXIM INJ 250MG", "ALKEM", "25460192", "06/27", 1, "18.60"),
        row("RANCAD TAB", "LUPIN", "RN260514", "04/28", 1, "356.60"),
        line,
        "  NET AMOUNT :            668.20",
        line,
    ]))