import json
from pathlib import Path

try:
    import openpyxl
except Exception as e:
    raise SystemExit("openpyxl is required: pip install openpyxl")


def snapshot_xlsx(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(p)
    wb = openpyxl.load_workbook(p, data_only=True)
    info: dict[str, list[tuple[str, str]]] = {}
    for ws in wb.worksheets:
        hdr = []
        # Capture first row up to 30 columns
        row = ws[1]
        for cell in row[:30]:
            val = cell.value
            hdr.append((cell.column_letter, "" if val is None else str(val)))
        info[ws.title] = hdr
    return {
        "file": str(p),
        "sheets": list(info.keys()),
        "headers": info,
    }


if __name__ == "__main__":
    import sys
    target = sys.argv[1] if len(sys.argv) > 1 else "templates/Stonewall_Commisary_Merged_Autocalc(1).xlsx"
    data = snapshot_xlsx(target)
    print(json.dumps(data, indent=2))

