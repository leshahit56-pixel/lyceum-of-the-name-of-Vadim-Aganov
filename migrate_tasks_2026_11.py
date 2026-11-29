"""Миграция базы после переработки задач (ноябрь 2026).

Что делает:
  1. Урок 6: «Разделитель тысяч» переехал с места 3 на место 7 — переносим статус и решение.
     Задачи 6.3, 6.6 и 6.9 заменены новыми — их статус и сохранённый код сбрасываются.
     (Выполняется один раз: отметка сохраняется в таблице applied_migrations.)
  2. Пересчитывает баллы всех учеников по новой шкале (лёгкие 5, средние 10, сложные 15,
     девятая задача урока 20) — по тому, какие задачи у них решены. Это можно запускать сколько угодно раз.

Запуск (сначала остановите сервер и сделайте копию базы!):
    python migrate_tasks_2026_11.py                 # база db/blogs.db
    python migrate_tasks_2026_11.py путь/к/базе.db
"""
import sqlite3
import sys

from tasks_data import get_tasks_for_lesson

MIGRATION_NAME = 'tasks_2026_11_lesson6'
LESSON_TABLES = {1: 'First_lesson', 2: 'Second_lesson', 3: 'Third_lesson', 4: 'Fourth_lesson',
                 5: 'Fifth_lesson', 6: 'Sixth_lesson', 7: 'Seventh_lesson', 8: 'Eighth_lesson'}
WORDS = ['one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine']
SOLVED = 2


def status_col(n):
    return f'exersize_{WORDS[n - 1]}'


def solution_col(n):
    return f'exersize_{WORDS[n - 1]}_solution'


def table_exists(con, name):
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def migrate_lesson6(con):
    con.execute('CREATE TABLE IF NOT EXISTS applied_migrations (name TEXT PRIMARY KEY)')
    if con.execute('SELECT 1 FROM applied_migrations WHERE name=?', (MIGRATION_NAME,)).fetchone():
        print('Урок 6: миграция уже была выполнена раньше — пропускаю.')
        return
    if table_exists(con, 'Sixth_lesson'):
        # «Разделитель тысяч»: место 3 → место 7
        con.execute(f'UPDATE Sixth_lesson SET {status_col(7)} = {status_col(3)}, '
                    f'{solution_col(7)} = {solution_col(3)}')
        # новые задачи на местах 3, 6, 9 — начинаются с чистого листа
        for n in (3, 6, 9):
            con.execute(f'UPDATE Sixth_lesson SET {status_col(n)} = 0, {solution_col(n)} = NULL')
        rows = con.execute('SELECT COUNT(*) FROM Sixth_lesson').fetchone()[0]
        print(f'Урок 6: обновлено строк учеников — {rows}.')
    con.execute('INSERT INTO applied_migrations (name) VALUES (?)', (MIGRATION_NAME,))


def recalc_scores(con):
    points = {lesson: {i: t['points'] for i, t in enumerate(get_tasks_for_lesson(lesson), 1)}
              for lesson in LESSON_TABLES}
    totals = {email: 0 for (email,) in con.execute('SELECT email FROM user_information')}
    for lesson, table in LESSON_TABLES.items():
        if not table_exists(con, table):
            continue
        cols = ', '.join(status_col(n) for n in range(1, 10))
        for row in con.execute(f'SELECT user_email, {cols} FROM {table}'):
            email, statuses = row[0], row[1:]
            if email in totals:
                totals[email] += sum(points[lesson][n] for n, st in enumerate(statuses, 1) if st == SOLVED)
    for email, total in totals.items():
        con.execute('UPDATE user_information SET scores = ? WHERE email = ?', (total, email))
    print(f'Баллы пересчитаны у {len(totals)} пользователей.')


def main():
    db_path = sys.argv[1] if len(sys.argv) > 1 else 'db/blogs.db'
    con = sqlite3.connect(db_path)
    try:
        with con:  # всё в одной транзакции: либо всё применится, либо ничего
            migrate_lesson6(con)
            recalc_scores(con)
    finally:
        con.close()
    print('Готово.')


if __name__ == '__main__':
    main()
