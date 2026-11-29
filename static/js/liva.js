// Общие скрипты оформления ЛиВА: тема, дата в шапке, рисунки на полях, след курсора.
(function () {
    const body = document.body;
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    // ---------- Тема: «бумага» / «доска» ----------
    function applyTheme(theme) {
        body.classList.toggle('dark', theme === 'dark');
        try {
            localStorage.setItem('theme', theme);
        } catch (e) {}
    }

    // оставлено глобальным: старые шаблоны вызывают setTheme('dark')
    window.setTheme = function (theme) {
        if (document.startViewTransition && !reduceMotion) {
            document.startViewTransition(() => applyTheme(theme));
        } else {
            applyTheme(theme);
        }
    };

    const switcher = document.getElementById('themeSwitch');
    if (switcher) {
        switcher.addEventListener('click', () => {
            window.setTheme(body.classList.contains('dark') ? 'light' : 'dark');
        });
    }

    // ---------- Дата, как в школьной тетради ----------
    const dateEl = document.querySelector('[data-date]');
    if (dateEl) {
        dateEl.textContent = new Date().toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' });
    }

    // ---------- Клик по подписи варианта ответа выбирает его ----------
    document.addEventListener('click', (e) => {
        const label = e.target.closest('.form-check label');
        if (!label || label.htmlFor) return;
        const input = label.parentElement.querySelector('.form-check-input');
        if (input) input.click();
    });

    // ---------- Подсказки к полям форм в стиле тетради ----------
    // Вместо системного окошка «Заполните это поле» под полем появляется
    // рукописная красная пометка, как у ошибок с сервера (.invalid-feedback).
    function fieldLabel(input) {
        const label = input.id && document.querySelector(`label[for="${input.id}"]`);
        return label ? label.textContent.trim() : '';
    }

    function validationText(input) {
        const v = input.validity;
        const isCode = input.name === 'verification_code';

        if (v.valueMissing) {
            if (input.type === 'email') return 'Сначала впишите почту';
            if (isCode) return 'Впишите код из письма';
            if (input.type === 'file') return 'Сначала выберите картинку';
            if (input.type === 'radio' || input.type === 'checkbox') return 'Выберите вариант';
            const name = fieldLabel(input);
            return name ? `Заполните поле «${name}»` : 'Это поле нужно заполнить';
        }
        if (v.typeMismatch && input.type === 'email') return 'Не похоже на почту — нужен адрес вида name@mail.ru';
        if (isCode && (v.patternMismatch || v.tooShort)) return 'Код — это 6 цифр из письма';
        if (v.tooShort) return `Слишком коротко — нужно хотя бы ${input.minLength} символов`;
        if (v.tooLong) return `Слишком длинно — не больше ${input.maxLength} символов`;
        return input.validationMessage;
    }

    function clearFieldError(input) {
        input.classList.remove('is-invalid');
        input.removeAttribute('aria-invalid');
        // убираем и нашу пометку, и пометку с сервера («Неверный код» и т.п.) —
        // ученик уже исправляет поле
        input.parentElement.querySelectorAll('.invalid-feedback').forEach((el) => el.remove());
    }

    let focusedInvalid = false;
    document.addEventListener('invalid', (e) => {
        const input = e.target;
        if (!(input instanceof HTMLInputElement || input instanceof HTMLTextAreaElement)) return;
        e.preventDefault(); // прячем системное окошко браузера

        // первое событие этой попытки отправки: снимаем старые пометки с полей,
        // которые уже исправлены (например, подставлены автозаполнением без набора)
        if (!focusedInvalid && input.form) {
            input.form.querySelectorAll('.is-invalid').forEach((el) => {
                if (el.validity && el.validity.valid) clearFieldError(el);
            });
        }

        clearFieldError(input);
        const note = document.createElement('div');
        note.className = 'invalid-feedback';
        note.id = (input.id || input.name || 'field') + '-error';
        note.setAttribute('role', 'alert');
        note.textContent = validationText(input);
        input.insertAdjacentElement('afterend', note);

        input.classList.add('is-invalid');
        input.setAttribute('aria-invalid', 'true');
        input.setAttribute('aria-describedby', note.id);

        // браузер ставит фокус на первое неверное поле сам, только если показывает
        // своё окошко — делаем это вручную
        if (!focusedInvalid) {
            focusedInvalid = true;
            input.focus({ preventScroll: false });
            if (!reduceMotion) {
                input.classList.remove('field-nudge');
                void input.offsetWidth; // перезапуск анимации при повторной ошибке
                input.classList.add('field-nudge');
            }
            setTimeout(() => { focusedInvalid = false; }, 0);
        }
    }, true);

    document.addEventListener('input', (e) => {
        const input = e.target;
        if (input.classList && input.classList.contains('is-invalid')) clearFieldError(input);
    });

    document.addEventListener('animationend', (e) => {
        if (e.animationName === 'nudge') e.target.classList.remove('field-nudge');
    });

    // ---------- Рисунки на полях слегка следуют за мышью ----------
    const doodles = document.querySelector('.doodles');
    if (doodles && !reduceMotion) {
        window.addEventListener('mousemove', (e) => {
            const x = (e.clientX / window.innerWidth - 0.5) * -14;
            const y = (e.clientY / window.innerHeight - 0.5) * -10;
            doodles.style.setProperty('--px', x.toFixed(1) + 'px');
            doodles.style.setProperty('--py', y.toFixed(1) + 'px');
        }, { passive: true });
    }

    // ---------- След курсора: карандаш на бумаге, мел на доске ----------
    const canvas = document.getElementById('trail');
    const finePointer = window.matchMedia('(pointer: fine)').matches;
    if (!canvas || reduceMotion || !finePointer) return;

    const ctx = canvas.getContext('2d');
    const points = [];
    const LIFE = 650;
    let dpr = 1;
    let running = false;

    function resize() {
        dpr = Math.min(window.devicePixelRatio || 1, 2);
        canvas.width = window.innerWidth * dpr;
        canvas.height = window.innerHeight * dpr;
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    resize();
    window.addEventListener('resize', resize);

    window.addEventListener('mousemove', (e) => {
        points.push({ x: e.clientX, y: e.clientY, t: performance.now() });
        if (!running) {
            running = true;
            requestAnimationFrame(frame);
        }
    }, { passive: true });

    function frame(now) {
        ctx.clearRect(0, 0, window.innerWidth, window.innerHeight);
        while (points.length && now - points[0].t > LIFE) points.shift();

        const chalk = body.classList.contains('dark');
        for (let i = 1; i < points.length; i++) {
            const a = points[i - 1];
            const b = points[i];
            const life = 1 - (now - b.t) / LIFE;
            if (chalk) {
                // мел: неровная, крошащаяся линия
                ctx.strokeStyle = `rgba(236, 232, 219, ${0.22 * life})`;
                ctx.lineWidth = 3.2 * life + 0.6;
                ctx.lineCap = 'round';
                ctx.beginPath();
                ctx.moveTo(a.x, a.y);
                ctx.lineTo(b.x, b.y);
                ctx.stroke();
                if (Math.random() < 0.35) {
                    ctx.fillStyle = `rgba(236, 232, 219, ${0.3 * life})`;
                    ctx.fillRect(b.x + (Math.random() - 0.5) * 8, b.y + (Math.random() - 0.5) * 8, 1.4, 1.4);
                }
            } else {
                // карандаш: тонкий графитовый штрих
                ctx.strokeStyle = `rgba(52, 60, 78, ${0.32 * life})`;
                ctx.lineWidth = 1.3;
                ctx.lineCap = 'round';
                ctx.beginPath();
                ctx.moveTo(a.x, a.y);
                ctx.lineTo(b.x, b.y);
                ctx.stroke();
            }
        }

        if (points.length) {
            requestAnimationFrame(frame);
        } else {
            running = false;
            ctx.clearRect(0, 0, window.innerWidth, window.innerHeight);
        }
    }
})();
