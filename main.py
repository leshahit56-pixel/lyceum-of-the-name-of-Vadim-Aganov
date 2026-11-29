from flask import Flask, render_template, request, session, redirect, url_for, abort
from functools import wraps
import smtplib
from email.message import EmailMessage
import hashlib
import hmac
import secrets
import threading
import time
from data.user import User
from data import db_session
import os
from datetime import timedelta
from checker import first_first
from flask import jsonify
from data.lesson_first import First_lesson
from data.lesson_second import Second_lesson
from data.third_lesson import Third_lesson
from data.fourth_lesson import Fourth_lesson
from data.fifth_lesson import Fifth_lesson
from data.sixth_lesson import Sixth_lesson
from data.seventh_lesson import Seventh_lesson
from data.eighth_lesson import Eighth_lesson
from werkzeug.utils import secure_filename
from tasks_data import get_tasks_for_lesson
from ai_prompt import (build_system_prompt, build_user_message, find_solution_leak, remove_code_blocks,
                       CORRECTION_MESSAGE)
from gigachat import GigaChat
from gigachat.models import Chat, Messages
from dotenv import load_dotenv
load_dotenv()


def load_secret_key():
    # Ключ подписывает cookie сессии: кто его знает, тот может войти под любым
    # пользователем. Поэтому он не должен лежать в репозитории.
    key = os.getenv('FLASK_SECRET_KEY')
    if key:
        return key
    key_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.flask_secret')
    if os.path.exists(key_file):
        with open(key_file, encoding='utf-8') as f:
            key = f.read().strip()
        if key:
            return key
    key = secrets.token_hex(32)
    with open(key_file, 'w', encoding='utf-8') as f:
        f.write(key)
    print('FLASK_SECRET_KEY не задан — сгенерирован новый ключ в файле .flask_secret')
    return key


app = Flask(__name__)
app.secret_key = load_secret_key()
app.permanent_session_lifetime = timedelta(days=30)
UPLOAD_FOLDER = 'static/uploads'
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}

app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 5 * 1024 * 1024  # аватар не больше 5 МБ

if not os.path.exists(UPLOAD_FOLDER):
    os.makedirs(UPLOAD_FOLDER)

# ---------- Уроки курса Python ----------
LESSON_MODELS = {1: First_lesson, 2: Second_lesson, 3: Third_lesson, 4: Fourth_lesson,
                 5: Fifth_lesson, 6: Sixth_lesson, 7: Seventh_lesson, 8: Eighth_lesson}
LESSON_SLUGS = {1: 'hello_world', 2: 'usloviya', 3: 'operators', 4: 'while',
                5: 'for', 6: 'strings', 7: 'spiski', 8: 'instrumenty'}
# учебник и название урока
LESSON_BOOKS = {
    1: ('/book_for_first_lessonn', 'Знакомство со средой'),
    2: ('/book_for_usloviya', 'Условный Оператор'),
    3: ('/book_for_operators', 'Операторы и встроенные функции'),
    4: ('/book_for_while', 'Цикл While, флаги'),
    5: ('/book_for_for', 'Цикл for'),
    6: ('/book_for_strings', 'Строки. Индексация и срезы'),
    7: ('/book_for_list', 'Списки в Python'),
    8: ('/book_for_list_and_strinng_operators', 'Инструменты для строк и списков'),
}
TASKS_PER_LESSON = 9
_TASK_WORDS = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
STATUS_COLUMNS = {i: f'exersize_{w}' for i, w in enumerate(_TASK_WORDS, 1)}
SOLUTION_COLUMNS = {i: f'exersize_{w}_solution' for i, w in enumerate(_TASK_WORDS, 1)}

# Статусы задач в таблицах уроков
NOT_SOLVED, FAILED, SOLVED = 0, 1, 2


def get_lesson_id(lesson_id):
    """Модель таблицы урока или None, если такого урока нет."""
    return LESSON_MODELS.get(lesson_id)


def count_solved(row):
    if not row:
        return 0
    return sum(1 for col in STATUS_COLUMNS.values() if getattr(row, col) == SOLVED)


def parse_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


# ---------- Коды подтверждения ----------
# Коды хранятся на сервере, а не в cookie: cookie Flask подписана, но не
# зашифрована, и код из неё можно было бы просто прочитать.
CODE_TTL = 600          # код действует 10 минут
CODE_RESEND_DELAY = 10  # не чаще одного письма в 10 секунд на почту
CODE_MAX_ATTEMPTS = 5   # после 5 неверных попыток код сгорает

_pending_codes = {}
_pending_codes_lock = threading.Lock()


def _code_digest(email, code):
    return hmac.new(app.secret_key.encode(), f'{email}:{code}'.encode(), hashlib.sha256).hexdigest()


def code_recently_sent(purpose, email):
    with _pending_codes_lock:
        entry = _pending_codes.get((purpose, email))
        return bool(entry) and time.time() - entry['sent'] < CODE_RESEND_DELAY


def issue_code(purpose, email):
    code = ''.join(str(secrets.randbelow(10)) for _ in range(6))
    now = time.time()
    with _pending_codes_lock:
        for key in [k for k, v in _pending_codes.items() if now - v['sent'] > CODE_TTL]:
            del _pending_codes[key]
        _pending_codes[(purpose, email)] = {'hash': _code_digest(email, code), 'sent': now, 'attempts': 0}
    return code


def verify_code(purpose, email, code):
    """True, если код верный. Использованный или просроченный код удаляется."""
    if not email or not code:
        return False
    with _pending_codes_lock:
        entry = _pending_codes.get((purpose, email))
        if not entry:
            return False
        if time.time() - entry['sent'] > CODE_TTL:
            del _pending_codes[(purpose, email)]
            return False
        entry['attempts'] += 1
        if hmac.compare_digest(entry['hash'], _code_digest(email, code.strip())):
            del _pending_codes[(purpose, email)]
            return True
        if entry['attempts'] >= CODE_MAX_ATTEMPTS:
            del _pending_codes[(purpose, email)]
        return False


def send_code_email(email, code):
    """Отправляет код на почту. Возвращает True, если письмо ушло (или код выведен в консоль при отладке)."""
    gmail_user = os.getenv('GMAIL_USER')
    gmail_password = os.getenv('GMAIL_PASSWORD')

    if not gmail_user or not gmail_password:
        print('Почта не настроена: задайте GMAIL_USER и GMAIL_PASSWORD в файле .env (образец — .env.example)')
        if app.debug:
            # Только при локальной отладке: чтобы можно было войти без настроенной почты
            print(f'[ОТЛАДКА] Код для {email}: {code}')
            return True
        return False

    try:
        msg = EmailMessage()
        msg.set_content(f"Код подтверждения: {code}")
        msg["Subject"] = f"Код {code}"
        msg["From"] = gmail_user
        msg["To"] = email

        with smtplib.SMTP("smtp.gmail.com", 587, timeout=15) as server:
            server.starttls()
            server.login(gmail_user, gmail_password)
            server.send_message(msg)
        return True
    except Exception as e:
        print(f'Не удалось отправить код на почту: {type(e).__name__}: {e}')
        if app.debug:
            print(f'[ОТЛАДКА] Код для {email}: {code}')
            return True
        return False


@app.route('/logout_force')
def logout_force():
    session.clear()
    return redirect(url_for('register'))


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'email' not in session:
            return redirect(url_for('if_not_auth'))
        if get_current_user() is None:
            # В cookie почта есть, а пользователя в базе нет (удалён или база
            # пересоздана) — без этого страницы падали на user.name.
            session.clear()
            return redirect(url_for('if_not_auth'))
        return f(*args, **kwargs)

    return decorated_function


def get_current_user():
    email = session.get('email')
    if not email:
        return None
    try:
        db_session.global_init('db/blogs.db')
        ses = db_session.create_session()
        user = ses.query(User).filter(User.email == email).first()
        ses.close()
        return user
    except:
        return None


def get_status_dict(lesson_id):
    status_dict = {i: NOT_SOLVED for i in STATUS_COLUMNS}
    email = session.get('email')
    model = get_lesson_id(lesson_id)
    if not email or not model:
        return status_dict

    db_session.global_init('db/blogs.db')
    ses = db_session.create_session()
    solution = ses.query(model).filter(model.user_email == email).first()
    ses.close()

    if solution:
        for num, col in STATUS_COLUMNS.items():
            status_dict[num] = getattr(solution, col) or NOT_SOLVED
    return status_dict


@app.context_processor
def inject_user():
    return dict(current_user=get_current_user())


@app.route('/')
def hello_window():
    if 'email' in session:
        return redirect(url_for('election_course'))
    return render_template('hello_window.html')


@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'GET':
        if 'email' in session:
            return redirect(url_for('election_course'))
        session.pop('pending_email', None)
        return render_template('registration.html', info=None, code_cheker=1, email_exists=False)
    elif request.method == 'POST':
        action = request.form.get('action')
        if action == 'verify':
            # Почта берётся только из pending_email: в 'email' она попадает
            # лишь после того, как код подтверждён.
            email = session.get('pending_email', '')
            input_code = request.form.get('verification_code')
            if not verify_code('register', email, input_code):
                return render_template('registration.html', info=1, code_cheker=0, email_exists=False)

            db_session.global_init('db/blogs.db')
            ses = db_session.create_session()
            if ses.query(User).filter(User.email == email).first():
                ses.close()
                return render_template('registration.html', info=None, code_cheker=0, email_exists=True)
            new_user = User()
            new_user.email = email
            new_user.name = request.form.get('name')
            new_user.surname = request.form.get('surname')
            new_user.patronymic = request.form.get('patronymic')
            ses.add(new_user)
            ses.commit()
            ses.close()
            session.clear()
            session.permanent = True
            session['email'] = email
            return redirect(url_for('election_course'))
        else:
            email = request.form.get('email', '').strip()
            session['pending_email'] = email

            if not email:
                return render_template('registration.html', info=0, code_cheker=1, email_exists=False)
            if code_recently_sent('register', email):
                return render_template('registration.html', info=1, code_cheker=1, email_exists=False)

            db_session.global_init('db/blogs.db')
            ses = db_session.create_session()
            user_check = ses.query(User).filter(User.email == email).first()
            ses.close()
            if user_check:
                return render_template('registration.html', info=None, code_cheker=0, email_exists=True)

            if not send_code_email(email, issue_code('register', email)):
                return render_template('registration.html', info=None, code_cheker=1, email_exists=False,
                                       mail_failed=True)
            return render_template('registration.html', info=1, code_cheker=1, email_exists=False)


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'GET':
        if 'email' in session:
            return redirect(url_for('election_course'))
        session.pop('email_first', None)
        return render_template('autorization.html', email_checker=False, email_exists=False)

    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'verify':
            email = session.get('pending_email', '')
            code = request.form.get('verification_code')
            if verify_code('login', email, code):
                session.clear()
                session.permanent = True
                session['email'] = email
                return redirect(url_for('election_course'))
            else:
                return render_template('autorization.html', email_checker=True, email_exists=False, code_exists=True)

        else:
            email = request.form.get('email', '').strip()
            session['pending_email'] = email

            if code_recently_sent('login', email):
                return render_template('autorization.html', email_checker=True, email_exists=False)

            db_session.global_init('db/blogs.db')
            ses = db_session.create_session()
            chek_email = ses.query(User).filter(User.email == email).first()
            ses.close()

            if chek_email:
                if not send_code_email(email, issue_code('login', email)):
                    return render_template('autorization.html', email=email, email_checker=False,
                                           email_exists=False, mail_failed=True)
                return render_template('autorization.html', email=email, email_checker=True, email_exists=False)
            else:
                return render_template('autorization.html', email=email, email_checker=False, email_exists=True)


@app.route('/election_course')
@login_required
def election_course():
    user = get_current_user()
    return render_template('election_course.html', Name=user.name, Surname=user.surname)


@app.route('/if_not_auth', methods=['GET', 'POST'])
def if_not_auth():
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'reg':
            return redirect(url_for('register'))
        elif action == 'aut':
            return redirect(url_for('login'))
    return render_template('if_not_autorization.html')


@app.route('/profile')
@login_required
def profile():
    user = get_current_user()
    email = session['email']

    db_session.global_init('db/blogs.db')
    ses = db_session.create_session()

    # Раньше учитывались только уроки 3–6 (36 задач) — теперь весь курс.
    total_tasks = len(LESSON_MODELS) * TASKS_PER_LESSON
    solved = 0
    for model in LESSON_MODELS.values():
        solved += count_solved(ses.query(model).filter(model.user_email == email).first())

    total_score = user.scores or 0

    # Место = 1 + число пользователей, у которых баллов строго больше.
    # Раньше при равных баллах место зависело от порядка строк в базе.
    rank = 1 + ses.query(User).filter(User.scores > total_score).count()

    progress = round(solved / total_tasks * 100) if total_tasks > 0 else 0

    courses = [
        {
            "name": "Основы программирования на Python",
            "score": total_score,
            "solved": solved,
            "total": total_tasks,
            "progress": progress
        }
    ]

    ses.close()

    return render_template('profile.html', courses=courses, rank=rank)


@app.route('/upload_avatar', methods=['POST'])
@login_required
def upload_avatar():
    if 'avatar' not in request.files:
        return redirect(url_for('profile'))

    file = request.files['avatar']
    if file.filename == '':
        return redirect(url_for('profile'))

    if file and allowed_file(file.filename):
        # Имя файла генерируем сами: secure_filename выкидывает кириллицу,
        # и «аватар.png» у всех превращался в «1_.png».
        ext = file.filename.rsplit('.', 1)[1].lower()
        db_session.global_init('db/blogs.db')
        ses = db_session.create_session()
        user = ses.query(User).filter(User.email == session['email']).first()
        filename = secure_filename(f"{user.id}_{secrets.token_hex(8)}.{ext}")
        file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))

        old_avatar = user.avatar
        user.avatar = filename
        ses.commit()
        ses.close()

        # Старый аватар больше не нужен — удаляем, чтобы папка не разрасталась
        if old_avatar and old_avatar != filename:
            old_path = os.path.join(app.config['UPLOAD_FOLDER'], secure_filename(old_avatar))
            try:
                os.remove(old_path)
            except OSError:
                pass

    return redirect(url_for('profile'))


@app.errorhandler(413)
def file_too_large(e):
    return redirect(url_for('profile'))


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('hello_window'))


@app.route('/course')
@login_required
def course():
    return redirect(url_for('election_course'))


@app.route('/course/python')
@login_required
def coursepython():
    email = session['email']
    db_session.global_init('db/blogs.db')
    ses = db_session.create_session()

    lesson_progress = {}
    for lesson_id, model in LESSON_MODELS.items():
        solved = count_solved(ses.query(model).filter(model.user_email == email).first())
        lesson_progress[lesson_id] = {"solved": solved, "total": TASKS_PER_LESSON,
                                      "percent": round(solved / TASKS_PER_LESSON * 100)}

    ses.close()
    return render_template('course_python.html', lesson_progress=lesson_progress)


@app.route('/test')
def test_selection():
    return render_template('test_selection.html')


@app.route('/test/1')
def test_1():
    return render_template('test_1.html')


@app.route('/test/2')
def test_2():
    return render_template('test_2.html')


@app.route('/test/3')
def test_3():
    return render_template('test_3.html')


@app.route('/test/4')
def test_4():
    return render_template('test_4.html')


@app.route('/test/5')
def test_5():
    return render_template('test_5.html')


@app.route('/test/6')
def test_6():
    return render_template('test_6.html')


@app.route('/book_for_first_lessonn')
def book_for_first():
    return render_template('book_for_first_lessonn.html')


@app.route('/course/python/lesson/<int:lesson_id>/task/<int:task_order>')
@login_required
def task(lesson_id, task_order):
    less = get_lesson_id(lesson_id)
    tasks = get_tasks_for_lesson(lesson_id)
    # task_order=0 раньше открывал последнюю задачу (tasks[-1]), а большие номера падали с 500
    if not less or not tasks or not 1 <= task_order <= len(tasks):
        abort(404)
    task = tasks[task_order - 1]

    db_session.global_init('db/blogs.db')
    ses = db_session.create_session()
    solution = ses.query(less).filter(less.user_email == session['email']).first()
    ses.close()

    if solution:
        solution_in_db = getattr(solution, SOLUTION_COLUMNS[task_order])
        if solution_in_db:
            task['starter_code'] = solution_in_db

        val = getattr(solution, STATUS_COLUMNS[task_order])
        if val == SOLVED:
            task['status'] = 'solved'
        elif val == FAILED:
            task['status'] = 'failed'

    status_dict = get_status_dict(lesson_id)
    back_url = url_for('lesson_operators', lesson=LESSON_SLUGS[lesson_id])

    return render_template('task.html', task=task, lesson_id=lesson_id, status_dict=status_dict, back_url=back_url)


def get_lesson_progress(lesson_id):
    status_dict = get_status_dict(lesson_id)
    solved = sum(1 for v in status_dict.values() if v == SOLVED)
    total = TASKS_PER_LESSON
    percent = round(solved / total * 100) if total > 0 else 0
    return {"solved": solved, "total": total, "percent": percent}


@app.route('/course/python/<lesson>')
@login_required
def lesson_operators(lesson):
    lessons = {slug: lesson_id for lesson_id, slug in LESSON_SLUGS.items()}
    if lesson not in lessons:
        abort(404)

    les = lessons[lesson]

    book_and_title = LESSON_BOOKS[les]

    progress = get_lesson_progress(les)

    lesson_info = get_tasks_for_lesson(les)

    description = []
    for i in lesson_info:
        description.append(i['title'])
    return render_template('all_lessons.html', status_dict=get_status_dict(les),
                           solved=progress['solved'], total=progress['total'], percent=progress['percent'],
                           book=book_and_title[0],
                           title=book_and_title[1], lesson_id=les, description=description)


@app.route('/book_for_operators')
def book_for_operators():
    return render_template('book_for_operators.html')


@app.route('/book_for_usloviya')
def usloviya():
    return render_template('book_for_usloviya.html')

@app.route('/book_for_while')
def book_for_while():
    return render_template('book_for_while.html')


@app.route('/book_for_for')
def book_for_for():
    return render_template('book_for_for.html')


@app.route('/book_for_strings')
def book_for_strings():
    return render_template('book_for_strings.html')

@app.route('/book_for_list')
def listt():
    return render_template('book_for_list.html')


@app.route('/book_for_list_and_strinng_operators')
def list_and_strinng_operators():
    return render_template('book_for_list_and_string_operators.html')


def add_verdict(lesson_id, exersize_id, code, verdict, email, points):
    db_session.global_init('db/blogs.db')
    ses = db_session.create_session()

    model = get_lesson_id(lesson_id)
    row = ses.query(model).filter(model.user_email == email).first()
    if not row:
        row = model(user_email=email)
        ses.add(row)

    status_col = STATUS_COLUMNS[exersize_id]
    verdict_in_db = getattr(row, status_col)

    if verdict_in_db == SOLVED:
        # Уже решённая задача остаётся решённой, баллы второй раз не начисляются
        verdict = SOLVED
    elif verdict == SOLVED:
        user = ses.query(User).filter(User.email == email).first()
        # у старых пользователей scores мог быть NULL — раньше тут было None + points
        user.scores = (user.scores or 0) + points

    setattr(row, status_col, verdict)
    setattr(row, SOLUTION_COLUMNS[exersize_id], code)

    try:
        ses.commit()
        return 'Задача успешно сохранена'
    except Exception:
        ses.rollback()
        return 'При загрузке задачи на сервер произошла ошибка'
    finally:
        ses.close()


SAVE_ERROR_VERDICT = ('ошибка при отправке задачи на сервер. Попробуйте снова или позвоните '
                      'в поддержку по номеру: +7 (910) 456-94-61')
MAX_CODE_LENGTH = 20_000


@app.route('/api/check_solution', methods=['POST'])
@login_required
def check_solution():
    data = request.get_json(silent=True) or {}
    code = data.get('code')
    lesson_id = parse_int(data.get('lesson_id'))
    task_order = parse_int(data.get('task_order'))

    tasks = get_tasks_for_lesson(lesson_id) if get_lesson_id(lesson_id) else []
    if not isinstance(code, str) or not tasks or task_order is None or not 1 <= task_order <= len(tasks):
        return jsonify({'verdict': 'некорректный запрос', 'error': 'Обновите страницу и попробуйте ещё раз.'}), 400
    if len(code) > MAX_CODE_LENGTH:
        return jsonify({'verdict': 'слишком длинное решение',
                        'error': f'Решение не должно быть длиннее {MAX_CODE_LENGTH} символов.'}), 400

    task = tasks[task_order - 1]
    result = first_first(code, task['tests'])

    verdict = SOLVED if result['verdict'] == 'ok' else FAILED
    save_decision = add_verdict(lesson_id, task_order, code, verdict, session['email'], task['points'])
    if save_decision != 'Задача успешно сохранена':
        result['verdict'] = SAVE_ERROR_VERDICT

    return jsonify(result)


MAX_CHAT_MESSAGE_LENGTH = 2000
MAX_CHAT_HISTORY = 50      # сколько сообщений хранить в базе (25 пар «вопрос–ответ»)
AI_CONTEXT_MESSAGES = 16   # сколько последних сообщений отправлять нейросети: длинная история
                           # «размывает» системный промпт, и модель начинает нарушать правила
MAX_CONTEXT_CODE = 5000    # символов кода ученика, которые видит ИИ
MAX_CONTEXT_CHECK = 1500   # символов результата проверки


def _optional_text(value, limit):
    return value[:limit] if isinstance(value, str) else None


@app.route('/api/ai_chat', methods=['POST'])
@login_required
def aichat():
    data = request.get_json(silent=True) or {}
    user_mes = data.get('message')
    lesson_id = parse_int(data.get('lesson_id'))
    less = get_lesson_id(lesson_id)

    if not less or not isinstance(user_mes, str) or not user_mes.strip():
        return jsonify({'error': 'Некорректный запрос. Обновите страницу.'}), 400
    user_mes = user_mes.strip()
    if len(user_mes) > MAX_CHAT_MESSAGE_LENGTH:
        return jsonify({'error': f'Сообщение слишком длинное (максимум {MAX_CHAT_MESSAGE_LENGTH} символов).'}), 400

    # Контекст задачи: ИИ должен знать условие (чтобы понимать, что именно нельзя решать за ученика),
    # текущий код и результат проверки (чтобы подводить к ошибке, а не гадать)
    tasks = get_tasks_for_lesson(lesson_id)
    task_order = parse_int(data.get('task_order'))
    task = tasks[task_order - 1] if task_order and 1 <= task_order <= len(tasks) else None
    system_prompt = build_system_prompt(lesson_id, LESSON_BOOKS[lesson_id][1], task)
    model_question = build_user_message(user_mes,
                                        code=_optional_text(data.get('code'), MAX_CONTEXT_CODE),
                                        last_check=_optional_text(data.get('last_check'), MAX_CONTEXT_CHECK))

    email = session['email']
    db_session.global_init('db/blogs.db')
    ses = db_session.create_session()
    try:
        row = ses.query(less).filter(less.user_email == email).first()
        if not row:
            row = less(user_email=email)
            ses.add(row)
        history = list(row.chat_history) if row.chat_history else []

        all_messages = [{'role': 'system', 'content': system_prompt}]
        all_messages.extend(history[-AI_CONTEXT_MESSAGES:])
        all_messages.append({'role': 'user', 'content': model_question})

        try:
            client = GigaChat(credentials=os.getenv('DEEPSEK_SECRET_KEY'), verify_ssl_certs=False)

            def ask(messages):
                response = client.chat(Chat(messages=[Messages(**msg) for msg in messages],
                                            temperature=0.4,  # меньше «творчества» — строже держится правил
                                            max_tokens=600))  # не даёт расписывать длинные ответы
                return response.choices[0].message.content

            ai_answer = ask(all_messages)
            # Если модель всё-таки выдала решение — просим переписать, а при повторе вырезаем код
            if find_solution_leak(ai_answer, task):
                print(f'ИИ выдал решение (урок {lesson_id}, задача {task_order}) — просим переписать')
                ai_answer = ask(all_messages + [{'role': 'assistant', 'content': ai_answer},
                                                {'role': 'user', 'content': CORRECTION_MESSAGE}])
                if find_solution_leak(ai_answer, task):
                    ai_answer = remove_code_blocks(ai_answer)
        except Exception as e:
            print(f'Ошибка GigaChat: {type(e).__name__}: {e}')
            return jsonify({'error': 'Нейросеть сейчас не отвечает. Попробуйте позже.'}), 502

        history.append({'role': 'user', 'content': user_mes})
        history.append({'role': 'assistant', 'content': ai_answer})
        # Обрезаем чётным числом, чтобы история всегда начиналась с вопроса ученика
        # (раньше срезалось по 3 сообщения и первым оказывался ответ ИИ)
        row.chat_history = history[-MAX_CHAT_HISTORY:]
        ses.commit()
        return jsonify({"answer": ai_answer})
    finally:
        ses.close()


@app.route('/api/chat_history/<lesson_id>', methods=['POST'])
@login_required
def load_history(lesson_id):
    less = get_lesson_id(parse_int(lesson_id))
    if not less:
        return jsonify({'messages': []}), 404

    db_session.global_init('db/blogs.db')
    ses = db_session.create_session()
    row = ses.query(less).filter(less.user_email == session['email']).first()
    history = row.chat_history if row and row.chat_history else []
    ses.close()

    return jsonify({'messages': history})


@app.route('/hello')
def hell0():
    return render_template('hi.html')


if __name__ == '__main__':
    db_session.global_init('db/blogs.db')
    # Локально (127.0.0.1) отладка включена по умолчанию. В Docker HOST=0.0.0.0,
    # и там отладчик Werkzeug выключен: через него можно выполнить любой код на сервере.
    host = os.getenv('HOST', '127.0.0.1')
    port = int(os.getenv('PORT', 8000))
    debug = os.getenv('FLASK_DEBUG', '1' if host == '127.0.0.1' else '0') == '1'

    # На Windows два сервера могут одновременно слушать один порт, и запросы
    # начинают попадать то в один, то в другой (коды «теряются», сессии слетают).
    # Проверяем только в первом процессе: перезапускающий процесс отладки
    # (WERKZEUG_RUN_MAIN) наследует уже открытый порт.
    if os.environ.get('WERKZEUG_RUN_MAIN') != 'true':
        import socket
        with socket.socket() as probe:
            probe.settimeout(0.5)
            if probe.connect_ex(('127.0.0.1' if host == '0.0.0.0' else host, port)) == 0:
                raise SystemExit(f'Порт {port} уже занят — скорее всего, сервер уже запущен в другом окне. '
                                 f'Остановите его (Ctrl+C или красный квадрат в PyCharm) и запустите снова.')

    app.run(host=host, port=port, debug=debug)
