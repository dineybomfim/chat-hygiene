from .common import human_bytes

COLUMNS = ("purged", "disk_now", "inside_db", "on_close")
HEADERS = ("Location", "Purged", "On disk now", "Inside DB", "On close")


class Ledger:
    def __init__(self, rows=None):
        self.rows = []
        for row in rows or []:
            self.rows.append(dict(row))

    def find(self, location):
        for row in self.rows:
            if row["location"] == location:
                return row
        return None

    def add(self, location, purged=None, disk_now=None, inside_db=None, on_close=None, note=""):
        row = self.find(location)
        if row is None:
            row = {"location": location, "purged": None, "disk_now": None, "inside_db": None, "on_close": None, "note": ""}
            self.rows.append(row)
        for column, value in zip(COLUMNS, (purged, disk_now, inside_db, on_close)):
            if value is None:
                continue
            row[column] = (row[column] or 0) + value
        if note:
            row["note"] = note
        return row

    def set(self, location, **values):
        row = self.find(location) or self.add(location)
        for key, value in values.items():
            row[key] = value
        return row

    def remove(self, location):
        self.rows = [r for r in self.rows if r["location"] != location]

    def totals(self):
        total = {}
        for column in COLUMNS:
            values = [r[column] for r in self.rows if r[column] is not None]
            total[column] = sum(values) if values else None
        return total

    def to_list(self):
        return [dict(r) for r in self.rows]

    def is_empty(self):
        return not self.rows

    def render(self, title=None):
        lines = []
        if title:
            lines.append(title)
        table = [HEADERS]
        for row in self.rows:
            table.append(
                (
                    row["location"],
                    cell(row["purged"]),
                    cell(row["disk_now"]),
                    cell(row["inside_db"]),
                    cell(row["on_close"], row.get("note")),
                )
            )
        total = self.totals()
        table.append(("total",) + tuple(cell(total[c]) for c in COLUMNS))
        widths = [max(len(str(r[i])) for r in table) for i in range(len(HEADERS))]
        for r in table:
            parts = [str(r[0]).ljust(widths[0])]
            parts.extend(str(r[i]).ljust(widths[i]) for i in range(1, len(HEADERS)))
            lines.append("  ".join(parts).rstrip())
        return "\n".join(lines)

    def summary(self):
        total = self.totals()
        parts = []
        if total["purged"]:
            parts.append(f"{human_bytes(total['purged'])} purged")
        if total["disk_now"]:
            parts.append(f"{human_bytes(total['disk_now'])} back on disk now")
        if total["inside_db"]:
            parts.append(f"{human_bytes(total['inside_db'])} free inside the database (Cursor reuses it)")
        if total["on_close"]:
            parts.append(f"{human_bytes(total['on_close'])} more goes back to disk the next time Cursor is closed")
        return "; ".join(parts) if parts else "nothing to free"


def cell(value, note=""):
    if value is None:
        text = "-"
    else:
        text = human_bytes(value)
    if note:
        text = f"{text} ({note})" if value is not None else note
    return text
