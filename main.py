import csv
import io
import sqlite3
from contextlib import contextmanager
from datetime import date

USE_MYSQL = False
DB_CONFIG = {"host": "localhost", "user": "root", "password": "your_password", "database": "school"}
LOAN_DAYS = 14
FINE_PER_DAY = 0.50


class LibraryError(Exception):
    pass


class ValidationError(LibraryError):
    pass


class NotFoundError(LibraryError):
    pass


class StockError(LibraryError):
    pass


class Database:
    def __init__(self):
        if USE_MYSQL:
            import mysql.connector
            self.conn = mysql.connector.connect(**DB_CONFIG)
        else:
            self.conn = sqlite3.connect(":memory:")
            self.conn.execute("PRAGMA foreign_keys = ON")
        self.cur = self.conn.cursor()
        print("Connection established successfully.")

    def _sql(self, sql):
        return sql.replace("?", "%s") if USE_MYSQL else sql

    def execute(self, sql, params=()):
        self.cur.execute(self._sql(sql), params)
        return self.cur.rowcount

    def executemany(self, sql, rows):
        self.cur.executemany(self._sql(sql), rows)

    def fetch_all(self, sql, params=()):
        self.cur.execute(self._sql(sql), params)
        return self.cur.fetchall()

    def fetch_one(self, sql, params=()):
        self.cur.execute(self._sql(sql), params)
        return self.cur.fetchone()

    def last_id(self):
        return self.cur.lastrowid

    def commit(self):
        self.conn.commit()

    @contextmanager
    def transaction(self):
        try:
            yield
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def close(self):
        self.cur.close()
        self.conn.close()
        print("Connection closed.")


def money(value):
    return f"{float(value):.2f}"


def print_table(headers, rows, widths):
    line = "".join(f"{h:<{w}}" for h, w in zip(headers, widths))
    print(line)
    print("-" * len(line))
    for row in rows:
        print("".join(f"{str(v):<{w}}" for v, w in zip(row, widths)))
    print(f"({len(rows)} row{'s' if len(rows) != 1 else ''})")


def section(title):
    print("\n" + "=" * 8 + f" {title} " + "=" * 8)


def validate_name(name):
    if not isinstance(name, str) or len(name.strip()) < 2:
        raise ValidationError("Name must have at least 2 characters.")
    if len(name) > 50:
        raise ValidationError("Name is too long (maximum 50 characters).")
    return name.strip()


def validate_price(price):
    try:
        price = float(price)
    except (TypeError, ValueError):
        raise ValidationError("Price must be a number.")
    if price <= 0 or price > 9999.99:
        raise ValidationError("Price must be between 0.01 and 9999.99.")
    return round(price, 2)


def validate_text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{label} must not be empty.")
    return value.strip()


def calc_fine(loan_date, return_date):
    days = (date.fromisoformat(return_date) - date.fromisoformat(loan_date)).days
    late = max(0, days - LOAN_DAYS)
    return days, late, late * FINE_PER_DAY


def create_schema(db):
    pk = "id INT AUTO_INCREMENT PRIMARY KEY" if USE_MYSQL else "id INTEGER PRIMARY KEY AUTOINCREMENT"
    for table in ("loans", "books", "students"):
        db.execute(f"DROP TABLE IF EXISTS {table}")
    db.execute("CREATE TABLE students (id INT PRIMARY KEY, name VARCHAR(50) NOT NULL)")
    db.execute(
        f"CREATE TABLE books ({pk}, Title VARCHAR(100) NOT NULL, Author VARCHAR(100) NOT NULL, "
        "Price DECIMAL(6,2) NOT NULL, Stock INT NOT NULL DEFAULT 0)")
    db.execute(
        f"CREATE TABLE loans ({pk}, student_id INT NOT NULL, book_id INT NOT NULL, "
        "loan_date VARCHAR(10) NOT NULL, return_date VARCHAR(10), fine DECIMAL(6,2) NOT NULL DEFAULT 0, "
        "FOREIGN KEY (student_id) REFERENCES students(id), FOREIGN KEY (book_id) REFERENCES books(id))")
    db.commit()
    print("Tables 'students', 'books' and 'loans' created.")


class StudentRepository:
    def __init__(self, db):
        self.db = db

    def add(self, student_id, name):
        name = validate_name(name)
        if self.db.fetch_one("SELECT id FROM students WHERE id = ?", (student_id,)):
            raise ValidationError(f"Student id {student_id} already exists.")
        with self.db.transaction():
            self.db.execute("INSERT INTO students (id, name) VALUES (?, ?)", (student_id, name))

    def add_many(self, students):
        for sid, name in students:
            validate_name(name)
        with self.db.transaction():
            self.db.executemany("INSERT INTO students (id, name) VALUES (?, ?)", students)
        print(f"{len(students)} records inserted into 'students'.")

    def get(self, student_id):
        row = self.db.fetch_one("SELECT id, name FROM students WHERE id = ?", (student_id,))
        if row is None:
            raise NotFoundError(f"Student {student_id} not found.")
        return row

    def all(self):
        return self.db.fetch_all("SELECT id, name FROM students ORDER BY id")

    def search(self, text):
        return self.db.fetch_all("SELECT id, name FROM students WHERE name LIKE ? ORDER BY id", (f"%{text}%",))

    def update_name(self, student_id, new_name):
        new_name = validate_name(new_name)
        self.get(student_id)
        with self.db.transaction():
            self.db.execute("UPDATE students SET name = ? WHERE id = ?", (new_name, student_id))
        print(f"Update: student {student_id} renamed to '{new_name}'.")

    def delete(self, student_id):
        self.get(student_id)
        active = self.db.fetch_one(
            "SELECT COUNT(*) FROM loans WHERE student_id = ? AND return_date IS NULL", (student_id,))[0]
        if active:
            raise LibraryError(f"Student {student_id} still has {active} active loan(s) and cannot be deleted.")
        with self.db.transaction():
            self.db.execute("DELETE FROM loans WHERE student_id = ?", (student_id,))
            self.db.execute("DELETE FROM students WHERE id = ?", (student_id,))
        print(f"Delete: student {student_id} removed.")

    def count(self):
        return self.db.fetch_one("SELECT COUNT(*) FROM students")[0]

    def show(self, title, rows=None):
        print(f"\n{title}")
        print_table(["id", "name"], self.all() if rows is None else rows, [6, 14])


class BookRepository:
    def __init__(self, db):
        self.db = db

    def add(self, title, author, price, stock=1):
        title = validate_text(title, "Title")
        author = validate_text(author, "Author")
        price = validate_price(price)
        if stock < 0:
            raise ValidationError("Stock cannot be negative.")
        with self.db.transaction():
            self.db.execute("INSERT INTO books (Title, Author, Price, Stock) VALUES (?, ?, ?, ?)",
                            (title, author, price, stock))
        return self.db.last_id()

    def add_many(self, books):
        for title, author, price, stock in books:
            self.add(title, author, price, stock)
        print(f"{len(books)} books inserted into 'books'.")

    def get_by_title(self, title):
        row = self.db.fetch_one("SELECT id, Title, Author, Price, Stock FROM books WHERE Title = ?", (title,))
        if row is None:
            raise NotFoundError(f"Book '{title}' not found.")
        return row

    def all(self, order="Title"):
        allowed = {"Title": "Title", "Price DESC": "Price DESC", "Price": "Price", "Author": "Author, Title"}
        return self.db.fetch_all(f"SELECT Title, Author, Price, Stock FROM books ORDER BY {allowed[order]}")

    def show(self, title, order="Title", rows=None):
        rows = self.all(order) if rows is None else rows
        formatted = [(t, a, money(p), s) for t, a, p, s in rows]
        print(f"\n{title}")
        print_table(["Title", "Author", "Price", "Stock"], formatted, [26, 14, 9, 6])

    def update_price(self, title, price):
        price = validate_price(price)
        self.get_by_title(title)
        with self.db.transaction():
            self.db.execute("UPDATE books SET Price = ? WHERE Title = ?", (price, title))
        print(f"Update: price of '{title}' set to ${price} and committed.")

    def delete(self, title):
        book = self.get_by_title(title)
        used = self.db.fetch_one("SELECT COUNT(*) FROM loans WHERE book_id = ?", (book[0],))[0]
        if used:
            raise LibraryError(f"'{title}' has loan records and cannot be deleted.")
        with self.db.transaction():
            self.db.execute("DELETE FROM books WHERE Title = ?", (title,))
        print(f"Delete: '{title}' removed and committed.")

    def by_author(self, author):
        return self.db.fetch_all("SELECT Title, Author, Price, Stock FROM books WHERE Author = ? ORDER BY Title",
                                 (author,))

    def statistics(self):
        cnt, total, avg, low, high = self.db.fetch_one(
            "SELECT COUNT(*), SUM(Price), AVG(Price), MIN(Price), MAX(Price) FROM books")
        print("\nBook statistics:")
        print(f"  Titles   : {cnt}")
        print(f"  Sum      : {money(total or 0)}")
        print(f"  Average  : {money(avg or 0)}")
        print(f"  Cheapest : {money(low or 0)}")
        print(f"  Highest  : {money(high or 0)}")

    def inventory_value(self):
        return float(self.db.fetch_one("SELECT COALESCE(SUM(Price * Stock), 0) FROM books")[0])

    def export_csv(self):
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(["Title", "Author", "Price", "Stock"])
        for t, a, p, s in self.all():
            writer.writerow([t, a, money(p), s])
        return buffer.getvalue()


class LibraryService:
    def __init__(self, db, students, books):
        self.db = db
        self.students = students
        self.books = books

    def borrow(self, student_id, title, on_date):
        with self.db.transaction():
            student = self.students.get(student_id)
            book = self.books.get_by_title(title)
            if book[4] <= 0:
                raise StockError(f"'{title}' is out of stock.")
            already = self.db.fetch_one(
                "SELECT COUNT(*) FROM loans WHERE student_id = ? AND book_id = ? AND return_date IS NULL",
                (student_id, book[0]))[0]
            if already:
                raise LibraryError(f"{student[1]} already has '{title}' on loan.")
            self.db.execute("INSERT INTO loans (student_id, book_id, loan_date) VALUES (?, ?, ?)",
                            (student_id, book[0], on_date))
            self.db.execute("UPDATE books SET Stock = Stock - 1 WHERE id = ?", (book[0],))
        print(f"Loan: {student[1]} borrowed '{title}' on {on_date}.")

    def give_back(self, student_id, title, on_date):
        with self.db.transaction():
            student = self.students.get(student_id)
            book = self.books.get_by_title(title)
            loan = self.db.fetch_one(
                "SELECT id, loan_date FROM loans WHERE student_id = ? AND book_id = ? AND return_date IS NULL",
                (student_id, book[0]))
            if loan is None:
                raise NotFoundError(f"No active loan of '{title}' for {student[1]}.")
            days, late, fine = calc_fine(str(loan[1]), on_date)
            self.db.execute("UPDATE loans SET return_date = ?, fine = ? WHERE id = ?", (on_date, fine, loan[0]))
            self.db.execute("UPDATE books SET Stock = Stock + 1 WHERE id = ?", (book[0],))
        print(f"Return: {student[1]} returned '{title}' after {days} days, late {late} days, fine ${money(fine)}.")

    def active_loans(self):
        return self.db.fetch_all(
            "SELECT s.name, b.Title, l.loan_date FROM loans l "
            "JOIN students s ON s.id = l.student_id JOIN books b ON b.id = l.book_id "
            "WHERE l.return_date IS NULL ORDER BY l.loan_date, s.name")

    def history(self):
        return self.db.fetch_all(
            "SELECT s.name, b.Title, l.loan_date, COALESCE(l.return_date, '-'), l.fine FROM loans l "
            "JOIN students s ON s.id = l.student_id JOIN books b ON b.id = l.book_id "
            "ORDER BY l.id")

    def loans_per_student(self):
        return self.db.fetch_all(
            "SELECT s.name, COUNT(l.id) FROM students s LEFT JOIN loans l ON l.student_id = s.id "
            "GROUP BY s.id, s.name ORDER BY COUNT(l.id) DESC, s.name")

    def top_books(self, limit=3):
        return self.db.fetch_all(
            "SELECT b.Title, COUNT(l.id) AS n FROM books b JOIN loans l ON l.book_id = b.id "
            f"GROUP BY b.id, b.Title ORDER BY n DESC, b.Title LIMIT {int(limit)}")

    def authors_summary(self):
        return self.db.fetch_all(
            "SELECT Author, COUNT(*), SUM(Stock), AVG(Price) FROM books GROUP BY Author ORDER BY Author")

    def total_fines(self):
        return float(self.db.fetch_one("SELECT COALESCE(SUM(fine), 0) FROM loans")[0])


def attempt(label, action):
    try:
        action()
    except LibraryError as e:
        print(f"{label} -> {type(e).__name__}: {e}")


def part_q21(db, students):
    section("PART 1 - Q21: students table")
    create_schema(db)
    students.add_many([(1, "Ahmed"), (2, "Sara"), (3, "Khalid"), (4, "Noura")])
    students.show("All students (after insert):")
    students.update_name(2, "Sarah")
    students.show("All students (after update):")
    students.delete(3)
    students.show("All students (after delete):")
    print("\n--- Extra: validation and search ---")
    attempt("Add id 1 again", lambda: students.add(1, "Duplicate"))
    attempt("Add empty name", lambda: students.add(9, " "))
    attempt("Update missing id", lambda: students.update_name(99, "Nobody"))
    students.show("Students whose name contains 'a':", students.search("a"))


def part_q22(books):
    section("PART 2 - Q22: books table")
    books.add_many([
        ("Python Programming", "Ravindran", 29.99, 3),
        ("Database Design", "R Champ", 39.95, 2),
        ("Web Development", "B Kavish", 24.99, 1),
    ])
    books.show("All books (after insert):")
    books.update_price("Python Programming", 19.99)
    books.show("All books (after update):")
    books.delete("Web Development")
    books.show("All books (after delete):")
    print("\n--- Extra: validation ---")
    attempt("Negative price", lambda: books.update_price("Database Design", -5))
    attempt("Unknown title", lambda: books.update_price("No Such Book", 10))
    attempt("Empty author", lambda: books.add("Empty Author Book", " ", 10))


def part_library(students, books, library):
    section("PART 3 - Extension: library loans")
    students.add_many([(5, "Fahad"), (6, "Maha")])
    books.add_many([
        ("Algorithms", "R Champ", 44.50, 2),
        ("Data Structures", "Ravindran", 34.00, 1),
        ("Machine Learning Basics", "B Kavish", 49.90, 4),
    ])
    students.show("All students:")
    books.show("All books:", order="Author")
    print()
    library.borrow(1, "Python Programming", "2026-11-01")
    library.borrow(2, "Python Programming", "2026-11-02")
    library.borrow(2, "Database Design", "2026-11-03")
    library.borrow(4, "Algorithms", "2026-11-03")
    library.borrow(5, "Algorithms", "2026-11-04")
    print("\n--- Error cases ---")
    attempt("Maha borrows Algorithms", lambda: library.borrow(6, "Algorithms", "2026-11-05"))
    attempt("Ahmed borrows Python Programming again", lambda: library.borrow(1, "Python Programming", "2026-11-06"))
    attempt("Student 99 borrows", lambda: library.borrow(99, "Data Structures", "2026-11-06"))
    attempt("Unknown book", lambda: library.borrow(6, "Unknown", "2026-11-06"))
    attempt("Delete Sarah with active loans", lambda: students.delete(2))
    attempt("Delete a borrowed book", lambda: books.delete("Algorithms"))
    print("\n--- Returns ---")
    library.give_back(1, "Python Programming", "2026-11-10")
    library.give_back(4, "Algorithms", "2026-12-01")
    attempt("Return without a loan", lambda: library.give_back(6, "Algorithms", "2026-12-02"))


def part_reports(books, library):
    section("PART 4 - Reports")
    print("\nActive loans:")
    print_table(["Student", "Book", "Loan date"], [(n, t, str(d)) for n, t, d in library.active_loans()],
                [12, 26, 12])
    print("\nLoan history:")
    print_table(["Student", "Book", "Loaned", "Returned", "Fine"],
                [(n, t, str(l), str(r), money(f)) for n, t, l, r, f in library.history()], [10, 26, 12, 12, 6])
    print("\nLoans per student:")
    print_table(["Student", "Loans"], library.loans_per_student(), [12, 6])
    print("\nMost borrowed books:")
    print_table(["Book", "Loans"], library.top_books(), [26, 6])
    print("\nSummary by author:")
    print_table(["Author", "Titles", "In stock", "Avg price"],
                [(a, c, s, money(p)) for a, c, s, p in library.authors_summary()], [14, 8, 10, 10])
    books.statistics()
    books.show("Books sorted by price (high to low):", order="Price DESC")
    books.show("Books by R Champ:", rows=books.by_author("R Champ"))
    print(f"\nInventory value (price x stock): ${money(books.inventory_value())}")
    print(f"Total fines collected          : ${money(library.total_fines())}")
    print("\nCSV export of the books table:")
    print(books.export_csv().rstrip())


def run_tests(db, students, books, library):
    section("PART 5 - Automated tests")
    results = []

    def check(label, condition):
        results.append(bool(condition))
        print(f"  [{'PASS' if condition else 'FAIL'}] {label}")

    def raises(error, action):
        try:
            action()
        except error:
            return True
        except Exception:
            return False
        return False

    check("empty student name is rejected", raises(ValidationError, lambda: students.add(50, "")))
    check("negative price is rejected", raises(ValidationError, lambda: books.add("X", "Y", -1)))
    check("duplicate student id is rejected", raises(ValidationError, lambda: students.add(1, "Again")))
    check("missing student raises NotFoundError", raises(NotFoundError, lambda: students.get(12345)))
    check("missing book raises NotFoundError", raises(NotFoundError, lambda: books.get_by_title("Nope")))
    books.add("Zero Stock Book", "Test Author", 5.00, 0)
    check("out-of-stock loan raises StockError", raises(StockError, lambda: library.borrow(6, "Zero Stock Book", "2026-12-03")))

    before = books.get_by_title("Data Structures")[4]

    def broken_transaction():
        with db.transaction():
            db.execute("UPDATE books SET Stock = Stock - 1 WHERE Title = ?", ("Data Structures",))
            raise RuntimeError("simulated failure")

    raises(RuntimeError, broken_transaction)
    check("failed transaction is rolled back", books.get_by_title("Data Structures")[4] == before)

    check("fine for 28 days is 7.00", calc_fine("2026-11-03", "2026-12-01") == (28, 14, 7.0))
    check("no fine within 14 days", calc_fine("2026-11-01", "2026-11-10")[2] == 0)
    check("stock is never negative", db.fetch_one("SELECT MIN(Stock) FROM books")[0] >= 0)
    check("every loan has a student and a book",
          db.fetch_one("SELECT COUNT(*) FROM loans l JOIN students s ON s.id = l.student_id "
                       "JOIN books b ON b.id = l.book_id")[0] == db.fetch_one("SELECT COUNT(*) FROM loans")[0])
    expected = sum(float(p) * s for _, _, p, s in books.all())
    check("inventory value matches manual sum", abs(books.inventory_value() - expected) < 0.001)
    check("CSV has one line per book plus header", len(books.export_csv().strip().split("\n")) == len(books.all()) + 1)
    passed = sum(results)
    print(f"\n{passed}/{len(results)} tests passed.")


def main():
    db = Database()
    students = StudentRepository(db)
    books = BookRepository(db)
    library = LibraryService(db, students, books)
    part_q21(db, students)
    part_q22(books)
    part_library(students, books, library)
    part_reports(books, library)
    run_tests(db, students, books, library)
    print()
    db.close()


main()
