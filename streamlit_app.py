import os
import sys
import sqlite3
import subprocess
import traceback
import shutil
import glob
from datetime import datetime

try:
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog
except ImportError:  # allows the database / PDF logic to be tested without a display
    tk = ttk = messagebox = filedialog = None

APP_TITLE = "Ghazi Iron Store Sahuka - POS System"


def _app_dir():
    """Folder jahan program (.py ya .exe) rakha hai - exe ho to exe ka folder."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _can_use_db(path):
    """True agar is path par database file khul sakti aur likhi ja sakti hai."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        conn = sqlite3.connect(path, timeout=5)
        conn.execute("CREATE TABLE IF NOT EXISTS _probe (x INTEGER)")
        conn.execute("DROP TABLE _probe")
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False


def resolve_data_dir():
    """Sab se pehle program ke folder me DB try karta hai (purana data wahin hoga).
    Agar wahan likhna mumkin na ho (Program Files, USB, temp folder, read-only)
    to Documents\\GhaziPOS ya LOCALAPPDATA use karta hai."""
    candidates = [
        _app_dir(),
        os.path.join(os.path.expanduser("~"), "Documents", "GhaziPOS"),
        os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "GhaziPOS"),
        os.path.join(os.path.expanduser("~"), "GhaziPOS"),
    ]
    for folder in candidates:
        if _can_use_db(os.path.join(folder, "ghazi_store.db")):
            return folder
    return candidates[0]


BASE_DIR = resolve_data_dir()
DB_FILE = os.path.join(BASE_DIR, "ghazi_store.db")
STORE_NAME = "GHAZI IRON STORE SAHUKA"
STORE_TAGLINE = "Steel, Cement, Bajri & Hardware Sales"
WALKIN_NAME = "General Customer"


def backup_dir():
    """Backups ko OneDrive me rakhta hai taake Windows reinstall hone par bhi data bacha rahe.
    OneDrive available na ho to Documents/GhaziPOS_Backups use hota hai."""
    one_drive = os.environ.get("OneDrive")
    if one_drive and os.path.isdir(one_drive):
        folder = os.path.join(one_drive, "GhaziPOS_Backups")
    else:
        folder = os.path.join(os.path.expanduser("~"), "Documents", "GhaziPOS_Backups")
    os.makedirs(folder, exist_ok=True)
    return folder


def create_database_backup(db_file=DB_FILE, keep=30):
    """SQLite backup API se consistent database copy banata hai."""
    if not os.path.exists(db_file):
        raise FileNotFoundError("Database file nahi mili.")
    folder = backup_dir()
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    target = os.path.join(folder, f"ghazi_store_{stamp}.db")
    latest = os.path.join(folder, "ghazi_store_latest.db")
    src = sqlite3.connect(db_file, timeout=10)
    try:
        for destination in (target, latest):
            dst = sqlite3.connect(destination)
            try:
                src.backup(dst)
            finally:
                dst.close()
    finally:
        src.close()
    # Sirf purane automatic backups remove karein; latest keep rahenge.
    backups = sorted(glob.glob(os.path.join(folder, "ghazi_store_*.db")), key=os.path.getmtime, reverse=True)
    for old in backups[keep:]:
        try:
            os.remove(old)
        except OSError:
            pass
    return target


def restore_database_backup(db_file=DB_FILE, parent=None):
    """Selected backup ko restore karta hai. Restore se pehle current DB ka safety backup banta hai."""
    if filedialog is None:
        raise RuntimeError("File dialog available nahi hai.")
    selected = filedialog.askopenfilename(
        parent=parent,
        title="Ghazi POS Backup Select Karein",
        initialdir=backup_dir(),
        filetypes=[("SQLite Database", "*.db"), ("All Files", "*.*")],
    )
    if not selected:
        return None
    if os.path.abspath(selected) == os.path.abspath(db_file):
        raise ValueError("Current database ko hi restore nahi kiya ja sakta.")
    if not messagebox.askyesno(
        "Restore Backup",
        "Selected backup restore hoga aur current data replace ho jayega.\n\n"
        "Restore se pehle current database ka safety backup bhi banaya jayega.\n\n"
        "Kya aap continue karna chahte hain?",
        parent=parent,
    ):
        return None

    create_database_backup(db_file)
    temp = db_file + ".restore_tmp"
    try:
        src = sqlite3.connect(selected, timeout=10)
        dst = sqlite3.connect(temp)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        os.replace(temp, db_file)
    finally:
        if os.path.exists(temp):
            try:
                os.remove(temp)
            except OSError:
                pass
    return selected


# =====================================================================
#  DATABASE + PDF LOGIC  (no UI code here)
# =====================================================================
class Store:
    def __init__(self, db_file=DB_FILE):
        self.db_file = db_file
        self.init_db()

    def connect(self):
        conn = sqlite3.connect(self.db_file)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    # ---------------- schema + migration ----------------
    def init_db(self):
        with self.connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS products (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT UNIQUE,
                    name TEXT NOT NULL,
                    rate REAL NOT NULL DEFAULT 0
                )
            """)

            # Every customer gets a unique code (C0001, C0002 ...).
            # The NAME is just a label now - it is NOT used to identify anybody.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS customers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT UNIQUE,
                    name TEXT NOT NULL,
                    phone TEXT,
                    created TEXT
                )
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS sales (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    customer_id INTEGER REFERENCES customers(id),
                    customer_name TEXT NOT NULL,
                    phone TEXT,
                    subtotal REAL NOT NULL DEFAULT 0,
                    discount REAL NOT NULL DEFAULT 0,
                    paid_amount REAL NOT NULL DEFAULT 0,
                    udhaar_amount REAL NOT NULL DEFAULT 0,
                    date TEXT NOT NULL
                )
            """)

            # Old database: add customer_id column if missing
            cols = {r[1] for r in conn.execute("PRAGMA table_info(sales)")}
            if "customer_id" not in cols:
                conn.execute("ALTER TABLE sales ADD COLUMN customer_id INTEGER REFERENCES customers(id)")

            # Items of every bill (so an old bill can be re-printed)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS sale_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sale_id INTEGER NOT NULL REFERENCES sales(id),
                    product_code TEXT,
                    item_name TEXT NOT NULL,
                    qty REAL NOT NULL,
                    rate REAL NOT NULL,
                    total REAL NOT NULL
                )
            """)

            if conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0:
                conn.executemany(
                    "INSERT INTO products (code, name, rate) VALUES (?, ?, ?)",
                    [
                        ("1", "Cement (Maple Leaf / Bestway / Packcem / Ecocem)", 1450),
                        ("2", "Bajri (Margalla / Sargodha)", 120),
                        ("3", "Pipe (PVC / GI)", 350),
                        ("4", "Flush Tank / Cistern", 2200),
                        ("5", "Sarya (Steel Rebar 60-Grade)", 260),
                    ],
                )

            self._migrate_old_customers(conn)

    def _migrate_old_customers(self, conn):
        """Old bills only had a customer name. Give each old name a code once."""
        names = conn.execute(
            """SELECT LOWER(TRIM(customer_name)), MIN(TRIM(customer_name))
               FROM sales
               WHERE customer_id IS NULL
                 AND LOWER(TRIM(customer_name)) <> LOWER(?)
               GROUP BY LOWER(TRIM(customer_name))""",
            (WALKIN_NAME,),
        ).fetchall()
        for lower_name, display_name in names:
            phone_row = conn.execute(
                """SELECT phone FROM sales
                   WHERE LOWER(TRIM(customer_name)) = ? AND COALESCE(phone,'') <> ''
                   ORDER BY id DESC LIMIT 1""",
                (lower_name,),
            ).fetchone()
            cid, _ = self._insert_customer(conn, display_name, phone_row[0] if phone_row else "")
            conn.execute(
                "UPDATE sales SET customer_id=? WHERE customer_id IS NULL AND LOWER(TRIM(customer_name))=?",
                (cid, lower_name),
            )

    def sales_total_col(self):
        with self.connect() as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(sales)")}
        return "subtotal" if "subtotal" in cols else "total_amount"

    # ---------------- products ----------------
    def list_products(self):
        with self.connect() as conn:
            return conn.execute("SELECT code, name, rate FROM products ORDER BY id").fetchall()

    def get_product_by_code(self, code):
        code = (code or "").strip()
        if not code:
            return None
        with self.connect() as conn:
            return conn.execute(
                "SELECT code, name, rate FROM products WHERE LOWER(code)=LOWER(?)", (code,)
            ).fetchone()

    def save_product(self, code, name, rate):
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO products(code,name,rate) VALUES(?,?,?) "
                "ON CONFLICT(code) DO UPDATE SET name=excluded.name, rate=excluded.rate",
                (code, name, rate),
            )
        try:
            create_database_backup(self.db_file)
        except Exception:
            pass

    # ---------------- customers ----------------
    def _insert_customer(self, conn, name, phone):
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur = conn.execute(
            "INSERT INTO customers (name, phone, created) VALUES (?,?,?)", (name, phone, now)
        )
        cid = cur.lastrowid
        code = f"C{cid:04d}"
        conn.execute("UPDATE customers SET code=? WHERE id=?", (code, cid))
        return cid, code

    def create_customer(self, name, phone=""):
        with self.connect() as conn:
            result = self._insert_customer(conn, name.strip(), (phone or "").strip())
        try:
            create_database_backup(self.db_file)
        except Exception:
            pass
        return result

    def find_customer_by_code(self, code):
        code = (code or "").strip()
        if not code:
            return None
        with self.connect() as conn:
            return conn.execute(
                "SELECT id, code, name, phone FROM customers WHERE UPPER(code)=UPPER(?)", (code,)
            ).fetchone()

    def find_customers_by_name(self, name):
        with self.connect() as conn:
            return conn.execute(
                "SELECT id, code, name, phone FROM customers WHERE LOWER(name)=LOWER(?)",
                (name.strip(),),
            ).fetchall()

    def update_customer(self, cid, name, phone):
        with self.connect() as conn:
            conn.execute("UPDATE customers SET name=?, phone=? WHERE id=?", (name, phone, cid))
        try:
            create_database_backup(self.db_file)
        except Exception:
            pass

    def search_customers(self, query=""):
        like = f"%{query.strip()}%"
        with self.connect() as conn:
            return conn.execute(
                """SELECT c.id, c.code, c.name, COALESCE(c.phone,''),
                          COALESCE((SELECT SUM(udhaar_amount) FROM sales s WHERE s.customer_id=c.id),0)
                   FROM customers c
                   WHERE c.code LIKE ? OR c.name LIKE ? OR COALESCE(c.phone,'') LIKE ?
                   ORDER BY c.id""",
                (like, like, like),
            ).fetchall()

    def balance(self, cid, before_sale_id=None):
        """Total udhaar of a customer (positive = customer owes us)."""
        if not cid:
            return 0.0
        sql = "SELECT COALESCE(SUM(udhaar_amount),0) FROM sales WHERE customer_id=?"
        params = [cid]
        if before_sale_id is not None:
            sql += " AND id < ?"
            params.append(before_sale_id)
        with self.connect() as conn:
            return float(conn.execute(sql, params).fetchone()[0] or 0)

    def clear_udhaar(self, cid, name, phone, amount):
        """Customer se udhaar ki payment receive karke balance reduce karta hai."""
        amount = float(amount)
        if amount <= 0:
            raise ValueError("Amount 0 se zyada hona chahiye.")

        current = self.balance(cid)
        if amount > current + 0.000001:
            raise ValueError(
                f"Payment current udhaar se zyada nahi ho sakti. "
                f"Current udhaar: Rs. {current:,.2f}"
            )

        date = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        total_col = self.sales_total_col()

        with self.connect() as conn:
            cur = conn.execute(
                f"""INSERT INTO sales
                    (customer_id, customer_name, phone, {total_col},
                     discount, paid_amount, udhaar_amount, date)
                    VALUES (?,?,?,?,?,?,?,?)""",
                (cid, name, phone, 0, 0, amount, -amount, date),
            )
            sale_id = cur.lastrowid
            try:
                create_database_backup(self.db_file)
            except Exception:
                pass
            return sale_id

    # ---------------- sales ----------------
    def create_sale(self, cid, name, phone, items, discount, paid):
        """items = [(product_code, item_name, qty, rate, total), ...]"""
        subtotal = sum(i[4] for i in items)
        discount = min(max(discount, 0), subtotal)
        paid = max(paid, 0)
        due = subtotal - discount - paid
        if not cid:                 # walk-in customer cannot hold advance / old udhaar
            due = max(0, due)
        date = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        total_col = self.sales_total_col()

        with self.connect() as conn:
            cur = conn.execute(
                f"""INSERT INTO sales
                    (customer_id, customer_name, phone, {total_col}, discount, paid_amount, udhaar_amount, date)
                    VALUES (?,?,?,?,?,?,?,?)""",
                (cid, name, phone, subtotal, discount, paid, due, date),
            )
            sale_id = cur.lastrowid
            conn.executemany(
                "INSERT INTO sale_items (sale_id, product_code, item_name, qty, rate, total) VALUES (?,?,?,?,?,?)",
                [(sale_id, *i) for i in items],
            )
        return sale_id

    def sales_for_customer(self, cid):
        total_col = self.sales_total_col()
        with self.connect() as conn:
            return conn.execute(
                f"""SELECT id, date, {total_col}, discount, paid_amount, udhaar_amount
                    FROM sales WHERE customer_id=? ORDER BY id DESC""",
                (cid,),
            ).fetchall()

    def daily_report(self, day):
        total_col = self.sales_total_col()
        with self.connect() as conn:
            return conn.execute(
                f"""SELECT COALESCE(SUM({total_col}),0),
                           COALESCE(SUM(paid_amount),0),
                           COALESCE(SUM(udhaar_amount),0)
                    FROM sales WHERE date LIKE ?""",
                (day + "%",),
            ).fetchone()

    # ---------------- PDF invoice ----------------
    def build_invoice_pdf(self, sale_id, folder=None):
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

        total_col = self.sales_total_col()
        with self.connect() as conn:
            sale = conn.execute(
                f"""SELECT id, customer_id, customer_name, phone, {total_col},
                           discount, paid_amount, udhaar_amount, date
                    FROM sales WHERE id=?""",
                (sale_id,),
            ).fetchone()
            if not sale:
                raise ValueError(f"Bill #{sale_id} nahi mila.")
            items = conn.execute(
                "SELECT item_name, qty, rate, total FROM sale_items WHERE sale_id=? ORDER BY id",
                (sale_id,),
            ).fetchall()
            cust_code = ""
            if sale[1]:
                row = conn.execute("SELECT code FROM customers WHERE id=?", (sale[1],)).fetchone()
                cust_code = row[0] if row else ""

        _, cid, cname, phone, subtotal, discount, paid, due, date = sale
        previous = self.balance(cid, before_sale_id=sale_id) if cid else 0.0
        new_balance = previous + due if cid else due

        folder = folder or os.path.join(BASE_DIR, "Invoices")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"Invoice_{sale_id}.pdf")

        styles = getSampleStyleSheet()
        title = ParagraphStyle("t", parent=styles["Title"], fontSize=20, spaceAfter=2)
        sub = ParagraphStyle("s", parent=styles["Normal"], alignment=1, textColor=colors.grey)
        normal = styles["Normal"]
        dark = colors.HexColor("#263238")

        doc = SimpleDocTemplate(
            path, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
            topMargin=15 * mm, bottomMargin=15 * mm, title=f"Invoice {sale_id}",
        )
        story = [
            Paragraph(STORE_NAME, title),
            Paragraph(STORE_TAGLINE, sub),
            Spacer(1, 8 * mm),
        ]

        info = Table(
            [
                ["Invoice #:", str(sale_id), "Date:", date],
                ["Customer:", cname, "Customer Code:", cust_code or "-"],
                ["Phone:", phone or "-", "", ""],
            ],
            colWidths=[28 * mm, 62 * mm, 32 * mm, 58 * mm],
        )
        info.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
            ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
            ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 10),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        story += [info, Spacer(1, 6 * mm)]

        data = [["#", "Item", "Qty", "Rate (Rs)", "Total (Rs)"]]
        for i, (name, qty, rate, total) in enumerate(items, 1):
            data.append([str(i), Paragraph(name, normal), f"{qty:g}", f"{rate:,.2f}", f"{total:,.2f}"])
        if not items:
            data.append(["", "(item details not stored for this old bill)", "", "", ""])

        table = Table(data, colWidths=[10 * mm, 83 * mm, 25 * mm, 30 * mm, 32 * mm], repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), dark),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 10),
            ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
            ("ALIGN", (0, 0), (0, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.lightgrey),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f7f8")]),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        story += [table, Spacer(1, 6 * mm)]

        rows = [
            ["Subtotal", f"Rs. {subtotal:,.2f}"],
            ["Discount", f"Rs. {discount:,.2f}"],
            ["Bill Amount", f"Rs. {subtotal - discount:,.2f}"],
        ]
        if cid:
            rows.append(["Purana Udhaar", f"Rs. {previous:,.2f}"])
        rows.append(["Paid", f"Rs. {paid:,.2f}"])
        if cid:
            label = "Baqaya Khata" if new_balance >= 0 else "Advance Jama"
            rows.append([label, f"Rs. {abs(new_balance):,.2f}"])
        else:
            rows.append(["Udhaar", f"Rs. {due:,.2f}"])

        totals = Table(rows, colWidths=[40 * mm, 40 * mm], hAlign="RIGHT")
        totals.setStyle(TableStyle([
            ("ALIGN", (1, 0), (1, -1), "RIGHT"),
            ("FONTSIZE", (0, 0), (-1, -1), 10),
            ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
            ("LINEABOVE", (0, -1), (-1, -1), 0.8, dark),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        story += [totals, Spacer(1, 12 * mm), Paragraph("Shukriya! Dobara tashreef layein.", sub)]

        doc.build(story)
        return path


# =====================================================================
#  OPEN / PRINT HELPERS
# =====================================================================
def open_file(path):
    if sys.platform.startswith("win"):
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.run(["open", path], check=False)
    else:
        subprocess.run(["xdg-open", path], check=False)


def print_file(path):
    """Send the PDF to the default printer. Falls back to opening it."""
    try:
        if sys.platform.startswith("win"):
            os.startfile(path, "print")
        else:
            subprocess.run(["lp", path], check=True)
    except Exception:
        open_file(path)
        raise


# =====================================================================
#  USER INTERFACE
# =====================================================================
class GhaziPOS:
    def __init__(self, root):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1220x780")
        self.root.minsize(1000, 680)
        self.root.configure(bg="#07182B")
        self._configure_ghazi_theme()

        self.store = Store()
        self.bill_data = []          # (product_code, name, qty, rate, total)
        self.selected_product = None

        self.build_ui()
        self._apply_ghazi_widget_colors(self.root)
        self.refresh_products()
        self.root.protocol("WM_DELETE_WINDOW", self.root.destroy)

    # ---------------- Ghazi navy/gold visual theme ----------------
    def _configure_ghazi_theme(self):
        self.colors = {
            "navy": "#07182B",
            "panel": "#102A43",
            "panel2": "#163752",
            "gold": "#F5B82E",
            "white": "#F7F9FC",
            "muted": "#B8C7D6",
            "entry": "#FFFFFF",
            "dark_text": "#102033",
        }
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=self.colors["panel"])
        style.configure("TLabel", background=self.colors["panel"], foreground=self.colors["white"], font=("Segoe UI", 10))
        style.configure("TButton", background=self.colors["gold"], foreground=self.colors["navy"],
                        font=("Segoe UI", 9, "bold"), padding=(9, 6), borderwidth=0)
        style.map("TButton", background=[("active", "#FFD36A"), ("pressed", "#D99A12")],
                  foreground=[("disabled", "#777777"), ("!disabled", self.colors["navy"])])
        style.configure("TEntry", fieldbackground=self.colors["entry"], foreground=self.colors["dark_text"], padding=5)
        style.configure("TCombobox", fieldbackground=self.colors["entry"], foreground=self.colors["dark_text"], padding=4)
        style.map("TCombobox", fieldbackground=[("readonly", self.colors["entry"])])
        style.configure("Treeview", background="#F7F9FC", fieldbackground="#F7F9FC",
                        foreground="#172B3A", rowheight=28, font=("Segoe UI", 10))
        style.configure("Treeview.Heading", background=self.colors["panel2"], foreground=self.colors["white"],
                        font=("Segoe UI", 10, "bold"), padding=7)
        style.map("Treeview", background=[("selected", self.colors["gold"])], foreground=[("selected", self.colors["navy"])])
        style.configure("TSeparator", background=self.colors["gold"])

    def _apply_ghazi_widget_colors(self, parent):
        """Style classic Tk widgets too; keep entries and tables readable."""
        for child in parent.winfo_children():
            try:
                if isinstance(child, tk.LabelFrame):
                    child.configure(bg=self.colors["panel"], fg=self.colors["gold"],
                                    font=("Segoe UI", 10, "bold"), bd=1, relief="groove")
                elif isinstance(child, tk.Frame):
                    if child is self.root.winfo_children()[0] if self.root.winfo_children() else False:
                        child.configure(bg=self.colors["navy"])
                    else:
                        child.configure(bg=self.colors["panel"])
                elif isinstance(child, tk.Label):
                    parent_bg = child.master.cget("bg") if "bg" in child.master.keys() else self.colors["panel"]
                    child.configure(bg=parent_bg, fg=self.colors["white"], font=("Segoe UI", 10))
                elif isinstance(child, tk.Button):
                    child.configure(bg=self.colors["gold"], fg=self.colors["navy"],
                                    activebackground="#FFD36A", activeforeground=self.colors["navy"],
                                    font=("Segoe UI", 9, "bold"), relief="flat", bd=0,
                                    cursor="hand2", padx=9, pady=5)
            except (tk.TclError, TypeError):
                pass
            self._apply_ghazi_widget_colors(child)

    # ---------------- UI ----------------
    def build_ui(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        header = tk.Frame(self.root, bg="#07182B", padx=14, pady=12,
                          highlightbackground="#F5B82E", highlightthickness=0)
        header.pack(fill="x")
        # Gold circular G mark made with Tk Canvas (no external logo file required).
        logo = tk.Canvas(header, width=54, height=54, bg="#07182B", highlightthickness=0)
        logo.create_oval(3, 3, 51, 51, outline="#F5B82E", width=3)
        logo.create_text(27, 26, text="G", fill="#F5B82E", font=("Segoe UI", 29, "bold"))
        logo.create_line(29, 39, 44, 39, fill="#F5B82E", width=3)
        logo.pack(side="left", padx=(0, 12))
        brand = tk.Frame(header, bg="#07182B")
        brand.pack(side="left", fill="y")
        tk.Label(brand, text=STORE_NAME, bg="#07182B", fg="#F5B82E",
                 font=("Segoe UI", 17, "bold")).pack(anchor="w")
        tk.Label(brand, text=STORE_TAGLINE, bg="#07182B", fg="#D5E0EA",
                 font=("Segoe UI", 9)).pack(anchor="w", pady=(2, 0))
        tk.Button(header, text="Stock Manager", command=self.open_product_manager).pack(side="right", padx=4)
        tk.Button(header, text="Sales Report", command=self.open_sales_report).pack(side="right", padx=4)
        tk.Button(header, text="Backup", command=self.manual_backup).pack(side="right", padx=4)
        tk.Button(header, text="Restore", command=self.restore_backup).pack(side="right", padx=4)
        tk.Button(header, text="Customers", command=self.open_customer_manager).pack(side="right", padx=4)

        main = tk.Frame(self.root, bg="#0B2035", padx=12, pady=12)
        main.pack(fill="both", expand=True)
        left = tk.Frame(main, bg="#102A43")
        left.pack(side="left", fill="both", expand=True, padx=(0, 10))
        right = tk.LabelFrame(main, text=" Checkout & Summary ", padx=12, pady=12,
                              bg="#102A43", fg="#F5B82E")
        right.pack(side="right", fill="y")

        # ---- Customer ----
        cust = tk.LabelFrame(left, text=" Customer Details ", padx=8, pady=8)
        cust.pack(fill="x", pady=(0, 8))

        tk.Label(cust, text="Customer Code:").grid(row=0, column=0, sticky="w", padx=4)
        self.cust_code = ttk.Entry(cust, width=12)
        self.cust_code.grid(row=0, column=1, sticky="w", padx=4)
        ttk.Button(cust, text="Find", width=6, command=self.pick_customer).grid(row=0, column=2, padx=2)
        ttk.Button(cust, text="New / Clear", command=self.clear_customer).grid(row=0, column=3, padx=2)

        tk.Label(cust, text="Name:").grid(row=1, column=0, sticky="w", padx=4, pady=(6, 0))
        self.cust_name = ttk.Entry(cust)
        self.cust_name.grid(row=1, column=1, columnspan=2, sticky="ew", padx=4, pady=(6, 0))
        tk.Label(cust, text="Phone:").grid(row=1, column=3, sticky="w", padx=4, pady=(6, 0))
        self.cust_phone = ttk.Entry(cust)
        self.cust_phone.grid(row=1, column=4, sticky="ew", padx=4, pady=(6, 0))
        cust.columnconfigure(1, weight=1)
        cust.columnconfigure(4, weight=1)

        tk.Label(cust, fg="#607d8b",
                 text="Purane customer ka code likh kar Enter dabayein. Naya customer: sirf naam likhein, "
                      "save par code khud ban jayega.").grid(row=2, column=0, columnspan=5, sticky="w", padx=4, pady=(6, 0))

        # ---- Item entry ----
        item = tk.LabelFrame(left, text=" Search & Add Product ", padx=8, pady=8)
        item.pack(fill="x", pady=4)

        tk.Label(item, text="Item Code:").grid(row=0, column=0, sticky="w")
        tk.Label(item, text="Or select item:").grid(row=0, column=1, columnspan=2, sticky="w", padx=(8, 0))

        self.item_code = ttk.Entry(item, width=10)
        self.item_code.grid(row=1, column=0, sticky="ew", pady=(2, 8))
        self.item_combo = ttk.Combobox(item, state="readonly")
        self.item_combo.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=(2, 8))
        self.item_combo.bind("<<ComboboxSelected>>", self.on_item_select)

        tk.Label(item, text="Qty / Weight:").grid(row=2, column=0, sticky="w")
        tk.Label(item, text="Rate (Rs):").grid(row=2, column=1, sticky="w", padx=(8, 0))
        self.item_qty = ttk.Entry(item, width=12)
        self.item_qty.grid(row=3, column=0, sticky="ew", padx=(0, 5))
        self.item_qty.insert(0, "1")
        self.item_rate = ttk.Entry(item, width=12)
        self.item_rate.grid(row=3, column=1, sticky="ew", padx=(8, 5))
        ttk.Button(item, text="Add Item", command=self.add_item).grid(row=3, column=2, sticky="ew", padx=(5, 0))

        item.columnconfigure(0, weight=1)
        item.columnconfigure(1, weight=2)
        item.columnconfigure(2, weight=1)

        self.lbl_item_info = tk.StringVar(value="Item code likh kar Enter dabayein (jaise 1).")
        tk.Label(item, textvariable=self.lbl_item_info, fg="#607d8b").grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(6, 0))

        # ---- Order table ----
        table_box = tk.LabelFrame(left, text=" Current Order ", padx=6, pady=6)
        table_box.pack(fill="both", expand=True, pady=(8, 0))

        cols = ("sr", "code", "name", "qty", "rate", "total")
        self.tree = ttk.Treeview(table_box, columns=cols, show="headings")
        headings = {"sr": "#", "code": "Code", "name": "Item Name", "qty": "Qty",
                    "rate": "Rate (Rs)", "total": "Total (Rs)"}
        widths = {"sr": 40, "code": 60, "name": 300, "qty": 80, "rate": 100, "total": 120}
        for col in cols:
            self.tree.heading(col, text=headings[col])
            self.tree.column(col, width=widths[col], anchor="center")
        self.tree.column("name", anchor="w")
        self.tree.pack(fill="both", expand=True, side="left")
        scroll = ttk.Scrollbar(table_box, orient="vertical", command=self.tree.yview)
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)

        ttk.Button(left, text="Remove Selected Item", command=self.remove_selected).pack(anchor="w", pady=6)

        # ---- Summary ----
        self.lbl_subtotal = tk.StringVar(value="Subtotal: Rs. 0.00")
        self.lbl_prev = tk.StringVar(value="Purana Udhaar: Rs. 0.00")
        self.lbl_total = tk.StringVar(value="Kul Raqam: Rs. 0.00")
        self.lbl_balance = tk.StringVar(value="Baqaya Khata: Rs. 0.00")

        tk.Label(right, textvariable=self.lbl_subtotal, font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=4)
        tk.Label(right, textvariable=self.lbl_prev).pack(anchor="w", pady=4)
        ttk.Separator(right).pack(fill="x", pady=8)

        row = tk.Frame(right)
        row.pack(fill="x", pady=4)
        tk.Label(row, text="Discount (Rs):").pack(side="left")
        self.discount = ttk.Entry(row, width=14)
        self.discount.pack(side="right")
        self.discount.insert(0, "0")

        row = tk.Frame(right)
        row.pack(fill="x", pady=4)
        tk.Label(row, text="Paid Amount:").pack(side="left")
        self.paid = ttk.Entry(row, width=14)
        self.paid.pack(side="right")
        self.paid.insert(0, "0")

        ttk.Separator(right).pack(fill="x", pady=8)
        tk.Label(right, textvariable=self.lbl_total, font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=4)
        tk.Label(right, textvariable=self.lbl_balance, font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=8)

        ttk.Button(right, text="Save Record",
                   command=lambda: self.save_bill(pdf=False, print_it=False)).pack(fill="x", pady=3)
        ttk.Button(right, text="Save + PDF Bill",
                   command=lambda: self.save_bill(pdf=True, print_it=False)).pack(fill="x", pady=3)
        ttk.Button(right, text="Save + PDF + Print",
                   command=lambda: self.save_bill(pdf=True, print_it=True)).pack(fill="x", pady=3)

        ttk.Separator(right).pack(fill="x", pady=8)
        ttk.Button(right, text="Check Customer Ledger", command=self.check_ledger).pack(fill="x", pady=3)
        ttk.Button(right, text="Udhaar Clear Karein", command=self.open_clear_udhaar).pack(fill="x", pady=3)

        # ---- key bindings ----
        for w in (self.discount, self.paid):
            w.bind("<KeyRelease>", lambda e: self.recalculate())

        self.cust_code.bind("<Return>", lambda e: self.lookup_customer())
        self.cust_name.bind("<Return>", lambda e: self.cust_phone.focus())
        self.cust_phone.bind("<Return>", lambda e: self.item_code.focus())

        self.item_code.bind("<Return>", lambda e: self.lookup_item_code())
        self.item_qty.bind("<Return>", lambda e: self.add_item())
        self.item_rate.bind("<Return>", lambda e: self.add_item())

        self.cust_name.focus()

    # ---------------- products / item code ----------------
    def refresh_products(self):
        products = self.store.list_products()
        self.item_combo["values"] = [f"{c} - {n}" for c, n, r in products]

    def set_selected_product(self, product):
        """product = (code, name, rate)"""
        self.selected_product = product
        code, name, rate = product
        self.item_code.delete(0, "end")
        self.item_code.insert(0, code)
        self.item_combo.set(f"{code} - {name}")
        self.item_rate.delete(0, "end")
        self.item_rate.insert(0, f"{rate:g}")
        self.lbl_item_info.set(f"Selected: {name}  @ Rs. {rate:,.2f}")

    def lookup_item_code(self):
        code = self.item_code.get().strip()
        product = self.store.get_product_by_code(code)
        if not product:
            self.selected_product = None
            self.lbl_item_info.set(f"Code '{code}' nahi mila.")
            messagebox.showwarning("Item nahi mila", f"Code '{code}' wala koi item maujood nahi.")
            self.item_code.select_range(0, "end")
            return
        self.set_selected_product(product)
        self.item_qty.focus()
        self.item_qty.select_range(0, "end")

    def on_item_select(self, event=None):
        code = self.item_combo.get().split(" - ", 1)[0]
        product = self.store.get_product_by_code(code)
        if product:
            self.set_selected_product(product)
            self.item_qty.focus()
            self.item_qty.select_range(0, "end")

    def add_item(self):
        # If user typed a code but did not press Enter, resolve it now.
        typed = self.item_code.get().strip()
        if typed and (not self.selected_product or self.selected_product[0].lower() != typed.lower()):
            product = self.store.get_product_by_code(typed)
            if not product:
                messagebox.showwarning("Item nahi mila", f"Code '{typed}' wala koi item maujood nahi.")
                return
            self.selected_product = product
        if not self.selected_product:
            messagebox.showwarning("Warning", "Pehle item code likhein ya item select karein.")
            return

        try:
            qty = float(self.item_qty.get().strip())
            rate = float(self.item_rate.get().strip())
            if qty <= 0 or rate < 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("Error", "Qty aur Rate sahi number mein likhein.")
            return

        code, name, _ = self.selected_product
        self.bill_data.append((code, name, qty, rate, qty * rate))

        self.selected_product = None
        self.item_code.delete(0, "end")
        self.item_combo.set("")
        self.item_qty.delete(0, "end")
        self.item_qty.insert(0, "1")
        self.item_rate.delete(0, "end")
        self.lbl_item_info.set(f"Added: {name}. Agla item code likhein.")
        self.refresh_tree()
        self.recalculate()
        self.item_code.focus()

    def refresh_tree(self):
        for i in self.tree.get_children():
            self.tree.delete(i)
        for idx, (code, name, qty, rate, total) in enumerate(self.bill_data, 1):
            self.tree.insert("", "end",
                             values=(idx, code, name, f"{qty:g}", f"{rate:,.2f}", f"{total:,.2f}"))

    def remove_selected(self):
        selected = self.tree.selection()
        if not selected:
            return
        indexes = sorted([int(self.tree.item(i)["values"][0]) - 1 for i in selected], reverse=True)
        for idx in indexes:
            if 0 <= idx < len(self.bill_data):
                del self.bill_data[idx]
        self.refresh_tree()
        self.recalculate()

    def open_product_manager(self):
        win = tk.Toplevel(self.root)
        win.title("Product Stock Manager")
        win.geometry("760x430")
        win.transient(self.root)

        form = tk.LabelFrame(win, text=" Add / Update Product ", padx=10, pady=10)
        form.pack(fill="x", padx=10, pady=10)
        tk.Label(form, text="Code").grid(row=0, column=0)
        tk.Label(form, text="Name").grid(row=0, column=1)
        tk.Label(form, text="Rate").grid(row=0, column=2)

        e_code = ttk.Entry(form, width=12)
        e_name = ttk.Entry(form, width=40)
        e_rate = ttk.Entry(form, width=15)
        e_code.grid(row=1, column=0, padx=5, pady=5)
        e_name.grid(row=1, column=1, padx=5, pady=5)
        e_rate.grid(row=1, column=2, padx=5, pady=5)

        table = ttk.Treeview(win, columns=("code", "name", "rate"), show="headings")
        table.heading("code", text="Code")
        table.heading("name", text="Name")
        table.heading("rate", text="Rate")
        table.column("code", width=100)
        table.column("name", width=430)
        table.column("rate", width=120)
        table.pack(fill="both", expand=True, padx=10, pady=5)

        def load_products():
            for i in table.get_children():
                table.delete(i)
            for code, name, rate in self.store.list_products():
                table.insert("", "end", values=(code, name, f"{rate:,.2f}"))

        def save_product():
            code, name, rate = e_code.get().strip(), e_name.get().strip(), e_rate.get().strip()
            if not code or not name:
                messagebox.showwarning("Warning", "Code aur Name zaroori hain.", parent=win)
                return
            try:
                self.store.save_product(code, name, float(rate))
            except ValueError:
                messagebox.showerror("Error", "Rate number mein likhein.", parent=win)
                return
            except Exception as exc:
                messagebox.showerror("Database Error", str(exc), parent=win)
                return
            self.refresh_products()
            load_products()
            for e in (e_code, e_name, e_rate):
                e.delete(0, "end")
            messagebox.showinfo("Success", "Product save ho gaya.", parent=win)

        def on_pick(event=None):
            sel = table.selection()
            if sel:
                code, name, rate = table.item(sel[0])["values"]
                e_code.delete(0, "end"); e_code.insert(0, str(code))
                e_name.delete(0, "end"); e_name.insert(0, name)
                e_rate.delete(0, "end"); e_rate.insert(0, str(rate).replace(",", ""))

        table.bind("<Double-1>", on_pick)
        ttk.Button(form, text="Save / Update", command=save_product).grid(row=1, column=3, padx=8)
        load_products()

    # ---------------- customers ----------------
    def clear_customer(self):
        for e in (self.cust_code, self.cust_name, self.cust_phone):
            e.delete(0, "end")
        self.recalculate()
        self.cust_name.focus()

    def fill_customer(self, code, name, phone):
        self.cust_code.delete(0, "end"); self.cust_code.insert(0, code)
        self.cust_name.delete(0, "end"); self.cust_name.insert(0, name)
        self.cust_phone.delete(0, "end"); self.cust_phone.insert(0, phone or "")
        self.recalculate()

    def lookup_customer(self):
        code = self.cust_code.get().strip()
        if not code:
            self.cust_name.focus()
            return
        cust = self.store.find_customer_by_code(code)
        if not cust:
            messagebox.showwarning("Customer nahi mila", f"Code '{code}' wala customer maujood nahi.")
            return
        self.fill_customer(cust[1], cust[2], cust[3])
        self.item_code.focus()

    def current_customer(self):
        """Customer row for the code typed in the box, or None."""
        return self.store.find_customer_by_code(self.cust_code.get())

    def pick_customer(self):
        self.open_customer_manager(select_mode=True)

    def open_customer_manager(self, select_mode=False):
        win = tk.Toplevel(self.root)
        win.title("Customers")
        win.geometry("760x500")
        win.transient(self.root)

        top = tk.Frame(win, padx=10, pady=10)
        top.pack(fill="x")
        tk.Label(top, text="Search (code / name / phone):").pack(side="left")
        q = ttk.Entry(top, width=28)
        q.pack(side="left", padx=6)

        tree = ttk.Treeview(win, columns=("code", "name", "phone", "bal"), show="headings")
        for col, title, w in [("code", "Code", 90), ("name", "Name", 280),
                              ("phone", "Phone", 150), ("bal", "Baqaya (Rs)", 130)]:
            tree.heading(col, text=title)
            tree.column(col, width=w, anchor="center" if col != "name" else "w")
        tree.pack(fill="both", expand=True, padx=10, pady=4)

        def load(event=None):
            for i in tree.get_children():
                tree.delete(i)
            for cid, code, name, phone, bal in self.store.search_customers(q.get()):
                tree.insert("", "end", values=(code, name, phone, f"{bal:,.2f}"))

        def selected_row():
            sel = tree.selection()
            return tree.item(sel[0])["values"] if sel else None

        def use_selected(event=None):
            row = selected_row()
            if row:
                self.fill_customer(str(row[0]), str(row[1]), str(row[2]))
                win.destroy()
                self.item_code.focus()

        def show_ledger():
            row = selected_row()
            if row:
                self.open_ledger_window(str(row[0]))

        q.bind("<KeyRelease>", load)
        tree.bind("<Double-1>", use_selected)

        bar = tk.Frame(win, padx=10, pady=6)
        bar.pack(fill="x")
        ttk.Button(bar, text="Use for Bill", command=use_selected).pack(side="left", padx=3)
        ttk.Button(bar, text="Ledger", command=show_ledger).pack(side="left", padx=3)

        add = tk.LabelFrame(win, text=" Add New Customer ", padx=8, pady=8)
        add.pack(fill="x", padx=10, pady=(4, 10))
        tk.Label(add, text="Name").grid(row=0, column=0)
        tk.Label(add, text="Phone").grid(row=0, column=1)
        n_name = ttk.Entry(add, width=34)
        n_phone = ttk.Entry(add, width=20)
        n_name.grid(row=1, column=0, padx=4)
        n_phone.grid(row=1, column=1, padx=4)

        def add_customer():
            name = n_name.get().strip()
            if not name:
                messagebox.showwarning("Warning", "Customer ka naam likhein.", parent=win)
                return
            _, code = self.store.create_customer(name, n_phone.get().strip())
            n_name.delete(0, "end"); n_phone.delete(0, "end")
            load()
            messagebox.showinfo("Customer Added", f"{name} ka code: {code}", parent=win)

        ttk.Button(add, text="Add", command=add_customer).grid(row=1, column=2, padx=8)
        load()

    # ---------------- billing ----------------
    def numbers(self):
        try:
            discount = float(self.discount.get().strip() or 0)
        except ValueError:
            discount = 0
        try:
            paid = float(self.paid.get().strip() or 0)
        except ValueError:
            paid = 0
        return discount, paid

    def recalculate(self):
        subtotal = sum(x[4] for x in self.bill_data)
        discount, paid = self.numbers()
        discount = min(max(discount, 0), subtotal)
        paid = max(paid, 0)

        cust = self.current_customer()
        previous = self.store.balance(cust[0]) if cust else 0.0
        total_with_previous = subtotal - discount + previous
        final_balance = total_with_previous - paid
        if not cust:
            final_balance = max(0, final_balance)

        self.lbl_subtotal.set(f"Subtotal: Rs. {subtotal:,.2f}")
        self.lbl_prev.set(f"Purana Udhaar: Rs. {previous:,.2f}")
        self.lbl_total.set(f"Kul Raqam: Rs. {total_with_previous:,.2f}")
        if final_balance < 0:
            self.lbl_balance.set(f"Advance Jama: Rs. {abs(final_balance):,.2f}")
        else:
            self.lbl_balance.set(f"Baqaya Khata: Rs. {final_balance:,.2f}")

    def resolve_customer(self):
        """Returns (customer_id or None, code, name, phone). Creates a new customer if needed."""
        code = self.cust_code.get().strip()
        name = self.cust_name.get().strip()
        phone = self.cust_phone.get().strip()

        if code:
            cust = self.store.find_customer_by_code(code)
            if not cust:
                raise ValueError(f"Customer code '{code}' nahi mila.")
            cid, ccode, old_name, old_phone = cust
            name = name or old_name
            if name != old_name or phone != (old_phone or ""):
                self.store.update_customer(cid, name, phone)
            return cid, ccode, name, phone

        if not name:
            return None, "", WALKIN_NAME, phone     # walk-in customer

        same = self.store.find_customers_by_name(name)
        if same:
            codes = ", ".join(c[1] for c in same)
            ok = messagebox.askyesno(
                "Is naam ka customer pehle se hai",
                f"'{name}' naam ke customer maujood hain (code: {codes}).\n\n"
                "Kya yeh bilkul NAYA aur alag customer hai?\n\n"
                "Yes = naya code banao\nNo = ruk jao, main code khud likhta hoon",
            )
            if not ok:
                self.cust_code.focus()
                raise ValueError("Purane customer ka code 'Customer Code' mein likh kar dobara try karein.")
        cid, ccode = self.store.create_customer(name, phone)
        return cid, ccode, name, phone

    def save_bill(self, pdf=False, print_it=False):
        if not self.bill_data:
            messagebox.showwarning("Warning", "Bill mein koi item nahi hai.")
            return

        try:
            cid, ccode, name, phone = self.resolve_customer()
        except ValueError as exc:
            messagebox.showwarning("Customer", str(exc))
            return

        discount, paid = self.numbers()
        items = [(c, n, q, r, t) for c, n, q, r, t in self.bill_data]
        sale_id = self.store.create_sale(cid, name, phone, items, discount, paid)

        backup_msg = ""
        try:
            backup_path = create_database_backup()
            backup_msg = f"\nAutomatic Backup: {backup_path}"
        except Exception as exc:
            backup_msg = f"\nBackup nahi ban saka: {exc}"

        msg = f"Bill #{sale_id} save ho gaya." + backup_msg
        if ccode:
            msg += f"\nCustomer Code: {ccode}"

        if pdf:
            try:
                path = self.store.build_invoice_pdf(sale_id)
                msg += f"\nPDF: {path}"
                if print_it:
                    try:
                        print_file(path)
                        msg += "\nPrinter ko bhej diya gaya."
                    except Exception as exc:
                        msg += f"\nPrint nahi ho saka ({exc}). PDF khol di gayi hai, wahan se print karein."
                else:
                    open_file(path)
            except ImportError:
                msg += "\n\nPDF nahi ban saki: 'reportlab' install nahi hai.\nCommand: pip install reportlab"
            except Exception as exc:
                msg += f"\n\nBill save hua lekin PDF nahi bani:\n{exc}"
        messagebox.showinfo("Success", msg)

        self.bill_data.clear()
        self.refresh_tree()
        self.clear_customer()
        self.discount.delete(0, "end"); self.discount.insert(0, "0")
        self.paid.delete(0, "end"); self.paid.insert(0, "0")
        self.recalculate()

    # ---------------- backup ----------------
    def manual_backup(self):
        try:
            path = create_database_backup()
            messagebox.showinfo("Backup Complete", f"Backup successfully ban gaya.\n\n{path}", parent=self.root)
        except Exception as exc:
            messagebox.showerror("Backup Error", str(exc), parent=self.root)

    def restore_backup(self):
        try:
            path = restore_database_backup(parent=self.root)
            if path:
                messagebox.showinfo(
                    "Restore Complete",
                    "Backup restore ho gaya.\n\nProgram ko band karke dobara open karein taake restored data load ho.",
                    parent=self.root,
                )
        except Exception as exc:
            messagebox.showerror("Restore Error", str(exc), parent=self.root)

    # ---------------- reports / ledger ----------------
    def open_sales_report(self):
        win = tk.Toplevel(self.root)
        win.title("Daily Sales Report")
        win.geometry("520x330")
        today = datetime.now().strftime("%Y-%m-%d")
        total, paid, udhaar = self.store.daily_report(today)

        tk.Label(win, text=f"Daily Sales Report - {today}", font=("Segoe UI", 14, "bold")).pack(pady=20)
        tk.Label(win, text=f"Total Sales: Rs. {total:,.2f}", font=("Segoe UI", 12)).pack(pady=5)
        tk.Label(win, text=f"Cash Received: Rs. {paid:,.2f}", font=("Segoe UI", 12)).pack(pady=5)
        tk.Label(win, text=f"Net Udhaar Change: Rs. {udhaar:,.2f}", font=("Segoe UI", 12)).pack(pady=5)

    def check_ledger(self):
        code = self.cust_code.get().strip()
        if not code:
            self.open_customer_manager()
            return
        self.open_ledger_window(code)

    def open_clear_udhaar(self, prefill_code=""):
        """Separate window for receiving payment against existing customer udhaar."""
        win = tk.Toplevel(self.root)
        win.title("Udhaar Clear Karein")
        win.geometry("430x330")
        win.transient(self.root)
        win.grab_set()

        frame = tk.LabelFrame(win, text=" Customer Udhaar Payment ", padx=12, pady=12)
        frame.pack(fill="both", expand=True, padx=12, pady=12)

        tk.Label(frame, text="Customer Code:").grid(row=0, column=0, sticky="w", pady=6)
        code_entry = ttk.Entry(frame, width=20)
        code_entry.grid(row=0, column=1, sticky="ew", pady=6)
        if prefill_code:
            code_entry.insert(0, prefill_code)

        ttk.Button(frame, text="Check", command=lambda: load_customer()).grid(
            row=0, column=2, padx=(6, 0)
        )

        current_var = tk.StringVar(value="Current Udhaar: Rs. 0.00")
        name_var = tk.StringVar(value="Customer: -")
        tk.Label(frame, textvariable=name_var, font=("Segoe UI", 10, "bold")).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(10, 4)
        )
        tk.Label(frame, textvariable=current_var, font=("Segoe UI", 12, "bold")).grid(
            row=2, column=0, columnspan=3, sticky="w", pady=4
        )

        tk.Label(frame, text="Clear Amount (Rs):").grid(row=3, column=0, sticky="w", pady=10)
        amount_entry = ttk.Entry(frame, width=20)
        amount_entry.grid(row=3, column=1, sticky="ew", pady=10)

        frame.columnconfigure(1, weight=1)

        selected = {"cust": None}

        def load_customer():
            code = code_entry.get().strip()
            cust = self.store.find_customer_by_code(code)
            if not cust:
                selected["cust"] = None
                name_var.set("Customer: -")
                current_var.set("Current Udhaar: Rs. 0.00")
                messagebox.showwarning(
                    "Customer nahi mila",
                    f"Code '{code}' wala customer maujood nahi.",
                    parent=win
                )
                return

            cid, ccode, name, phone = cust
            bal = self.store.balance(cid)
            selected["cust"] = cust
            name_var.set(f"Customer: {name} ({ccode})")
            current_var.set(f"Current Udhaar: Rs. {max(bal, 0):,.2f}")
            amount_entry.delete(0, "end")
            amount_entry.insert(0, f"{max(bal, 0):g}")
            amount_entry.focus()

        def save_payment():
            if not selected["cust"]:
                load_customer()
                if not selected["cust"]:
                    return

            try:
                amount = float(amount_entry.get().strip())
                if amount <= 0:
                    raise ValueError
            except ValueError:
                messagebox.showerror(
                    "Invalid Amount",
                    "Clear amount sahi number mein likhein.",
                    parent=win
                )
                return

            cid, ccode, name, phone = selected["cust"]
            try:
                sale_id = self.store.clear_udhaar(cid, name, phone, amount)
                backup_path = create_database_backup()
                new_bal = self.store.balance(cid)
                messagebox.showinfo(
                    "Udhaar Clear",
                    f"Rs. {amount:,.2f} receive ho gaye.\n\n"
                    f"Customer: {name}\n"
                    f"Remaining Udhaar: Rs. {max(new_bal, 0):,.2f}\n"
                    f"Payment Record #: {sale_id}",
                    parent=win
                )
                win.destroy()
                self.recalculate()
            except Exception as exc:
                messagebox.showerror("Payment Error", str(exc), parent=win)

        ttk.Button(frame, text="Save / Udhaar Clear", command=save_payment).grid(
            row=4, column=0, columnspan=3, sticky="ew", pady=(12, 5)
        )
        ttk.Button(frame, text="Cancel", command=win.destroy).grid(
            row=5, column=0, columnspan=3, sticky="ew", pady=3
        )

        code_entry.bind("<Return>", lambda e: load_customer())
        amount_entry.bind("<Return>", lambda e: save_payment())

        if prefill_code:
            load_customer()
        else:
            code_entry.focus()

    def open_ledger_window(self, code):
        cust = self.store.find_customer_by_code(code)
        if not cust:
            messagebox.showwarning("Customer nahi mila", f"Code '{code}' wala customer maujood nahi.")
            return
        cid, ccode, name, phone = cust
        rows = self.store.sales_for_customer(cid)

        win = tk.Toplevel(self.root)
        win.title(f"Ledger - {ccode} - {name}")
        win.geometry("820x480")

        tk.Label(win, text=f"Customer Ledger: {name}  ({ccode})",
                 font=("Segoe UI", 13, "bold")).pack(pady=(10, 0))
        tk.Label(win, text=f"Phone: {phone or '-'}").pack()

        tree = ttk.Treeview(win, columns=("id", "date", "total", "discount", "paid", "due"), show="headings")
        for col, title, width in [("id", "Bill #", 70), ("date", "Date", 160), ("total", "Sale", 120),
                                  ("discount", "Discount", 100), ("paid", "Paid", 110), ("due", "Udhaar", 110)]:
            tree.heading(col, text=title)
            tree.column(col, width=width, anchor="center")
        tree.pack(fill="both", expand=True, padx=10, pady=10)

        for sid, date, total, discount, paid, due in rows:
            tree.insert("", "end", values=(sid, date, f"{total:,.2f}", f"{discount:,.2f}",
                                           f"{paid:,.2f}", f"{due:,.2f}"))

        balance = self.store.balance(cid)
        text = (f"Baqaya Udhaar: Rs. {balance:,.2f}" if balance >= 0
                else f"Advance Jama: Rs. {abs(balance):,.2f}")
        tk.Label(win, text=text, font=("Segoe UI", 11, "bold")).pack(pady=4)

        def selected_sale():
            sel = tree.selection()
            if not sel:
                messagebox.showinfo("Bill chunein", "Pehle list mein se koi bill select karein.", parent=win)
                return None
            return int(tree.item(sel[0])["values"][0])

        def view_pdf():
            sid = selected_sale()
            if sid:
                try:
                    open_file(self.store.build_invoice_pdf(sid))
                except Exception as exc:
                    messagebox.showerror("PDF Error", str(exc), parent=win)

        def print_pdf():
            sid = selected_sale()
            if sid:
                try:
                    print_file(self.store.build_invoice_pdf(sid))
                except Exception as exc:
                    messagebox.showerror("Print Error", str(exc), parent=win)

        bar = tk.Frame(win)
        bar.pack(pady=(0, 10))
        ttk.Button(bar, text="Bill PDF Dekhein", command=view_pdf).pack(side="left", padx=4)
        ttk.Button(bar, text="Bill Print Karein", command=print_pdf).pack(side="left", padx=4)
        ttk.Button(
            bar, text="Udhaar Clear Karein",
            command=lambda: self.open_clear_udhaar(ccode)
        ).pack(side="left", padx=4)


def run_app():
    try:
        root = tk.Tk()
        GhaziPOS(root)
        root.mainloop()
    except Exception as exc:
        print("\nAPPLICATION ERROR:")
        traceback.print_exc()
        try:
            messagebox.showerror("Application Error", f"Program start nahi ho saka:\n\n{exc}\n\nDatabase path:\n{DB_FILE}")
        except Exception:
            pass


if __name__ == "__main__":
    run_app()
