// Безопасное отображение ответов ИИ-преподавателя с разметкой Markdown.
//
// Поддерживается то, что разрешено в промпте (ai_prompt.py): абзацы, **жирный**, *курсив*,
// `код`, списки «- » и «1. », блоки ```python```. Весь текст СНАЧАЛА экранируется, и только
// потом в него добавляются наши теги — поэтому HTML или <script> из ответа нейросети
// никогда не выполнится.
(function () {
    function escapeHtml(value) {
        return String(value ?? '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    // Строчное оформление: `код`, **жирный**, *курсив*. Лишние обратные кавычки убираются.
    function renderInline(text) {
        const codes = [];
        let out = text.replace(/`([^`\n]+)`/g, (_, code) => {
            codes.push(`<code class="md-code">${escapeHtml(code)}</code>`);
            return `\u0000${codes.length - 1}\u0000`;
        });
        out = escapeHtml(out.replace(/`/g, ''));
        out = out
            .replace(/\*\*(?=\S)([\s\S]*?\S)\*\*/g, '<strong>$1</strong>')
            .replace(/__(?=\S)([\s\S]*?\S)__/g, '<strong>$1</strong>')
            .replace(/(^|[^\w*])\*(?=\S)([^*\n]*?\S)\*(?!\w)/g, '$1<em>$2</em>');
        return out.replace(/\u0000(\d+)\u0000/g, (_, i) => codes[Number(i)]);
    }

    function renderMarkdown(source) {
        const blocks = [];
        // 1. Блоки кода ```...``` вынимаем целиком (в том числе незакрытый в конце ответа)
        let text = String(source ?? '').replace(/\r\n?/g, '\n')
            .replace(/```[ \t]*([\w+-]*)[^\n]*\n?([\s\S]*?)(?:```|$)/g, (_, lang, code) => {
                blocks.push({ lang: (lang || '').toLowerCase(), code: code.replace(/\n+$/, '') });
                return `\n\u0001${blocks.length - 1}\u0001\n`;
            });

        // 2. Построчно собираем абзацы и списки
        const html = [];
        let paragraph = [];
        let list = null; // { tag: 'ul' | 'ol', items: [] }

        const flushParagraph = () => {
            if (paragraph.length) html.push(`<p>${paragraph.map(renderInline).join('<br>')}</p>`);
            paragraph = [];
        };
        const flushList = () => {
            if (list) html.push(`<${list.tag}>${list.items.map((it) => `<li>${renderInline(it)}</li>`).join('')}</${list.tag}>`);
            list = null;
        };

        for (const rawLine of text.split('\n')) {
            const line = rawLine.replace(/\s+$/, '');
            const block = line.match(/^\u0001(\d+)\u0001$/);
            const bullet = line.match(/^\s*(?:[-*•]|(\d+)[.)])\s+(.*)$/);
            const heading = line.match(/^\s*#{1,6}\s+(.*)$/);

            if (block) {
                flushParagraph(); flushList();
                const { lang, code } = blocks[Number(block[1])];
                if (code.trim()) html.push(`<pre class="md-pre cm-s-liva" data-lang="${escapeHtml(lang)}"><code>${escapeHtml(code)}</code></pre>`);
            } else if (!line.trim()) {
                flushParagraph(); flushList();
            } else if (heading) {
                flushParagraph(); flushList();
                html.push(`<p class="md-h">${renderInline(heading[1])}</p>`);
            } else if (bullet) {
                flushParagraph();
                const tag = bullet[1] ? 'ol' : 'ul';
                if (list && list.tag !== tag) flushList();
                if (!list) list = { tag, items: [] };
                list.items.push(bullet[2]);
            } else if (list && /^\s{2,}/.test(rawLine)) {
                list.items[list.items.length - 1] += ' ' + line.trim(); // продолжение пункта
            } else {
                flushList();
                paragraph.push(line.trim());
            }
        }
        flushParagraph(); flushList();
        return html.join('');
    }

    // Подсветка блоков кода той же схемой, что и редактор (тема liva)
    function highlightCode(root) {
        if (!window.CodeMirror || !CodeMirror.runMode) return;
        root.querySelectorAll('pre.md-pre:not([data-done])').forEach((pre) => {
            const lang = pre.dataset.lang;
            if (lang && !['python', 'py', 'python3'].includes(lang)) return;
            const code = pre.querySelector('code');
            CodeMirror.runMode(code.textContent, 'python', code);
            pre.dataset.done = '1';
        });
    }

    window.LivaMarkdown = { render: renderMarkdown, highlight: highlightCode, escapeHtml };
})();
