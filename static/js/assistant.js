(() => {
    const root = document.querySelector('[data-assistant]');
    if (!root) return;
    const form = root.querySelector('[data-question-form]');
    const question = form.querySelector('textarea');
    const messages = root.querySelector('[data-messages]');
    const status = root.querySelector('[data-status]');
    const clear = root.querySelector('[data-clear]');
    const suggestions = root.querySelector('[data-suggestions]');
    const history = [];
    let busy = false;
    function message(text, role) {
        const article = document.createElement('article');
        article.className = 'assistant-message ' + role;
        const body = document.createElement('p');
        body.textContent = text;
        article.append(body);
        messages.append(article);
        return article;
    }
    function safeLink(raw) {
        const url = new URL(raw, location.origin);
        return url.protocol === 'https:' || (url.origin === location.origin && url.protocol === location.protocol);
    }
    async function ask(text) {
        if (busy || !text.trim()) return;
        busy = true;
        const previous = history.slice(-6);
        message(text, 'user');
        question.value = '';
        question.disabled = true;
        status.textContent = root.dataset.wait;
        root.querySelectorAll('button').forEach(button => button.disabled = true);
        let failure = root.dataset.error;
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 35000);
        try {
            const response = await fetch(root.dataset.endpoint, {
                method: 'POST', credentials: 'same-origin', signal: controller.signal,
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({question: text, history: previous}),
            });
            if (!response.ok) {
                if (response.status === 429) {
                    const error = await response.json();
                    failure = error.detail || failure;
                }
                throw new Error();
            }
            const data = await response.json();
            const article = message(data.answer, 'assistant');
            const sources = document.createElement('details');
            sources.open = data.mode === 'sources';
            const title = document.createElement('summary');
            title.textContent = root.dataset.sources || 'Sources';
            sources.append(title);
            for (const source of data.sources) {
                if (!safeLink(source.url)) continue;
                const item = document.createElement('div');
                item.className = 'assistant-source';
                const link = document.createElement('a');
                link.href = source.url;
                link.target = root.dataset.app === '1' ? '_self' : '_blank';
                link.rel = 'noopener';
                link.textContent = '[' + source.id + '] ' + source.title;
                const detail = document.createElement('small');
                detail.textContent = source.detail;
                item.append(link, detail);
                sources.append(item);
            }
            if (data.sources.length) article.append(sources);
            history.push({role: 'user', content: text}, {role: 'assistant', content: data.answer.slice(0, 2000)});
            history.splice(0, Math.max(0, history.length - 6));
            status.textContent = '';
        } catch (_) {
            status.textContent = failure;
            question.value = text;
        } finally {
            clearTimeout(timer);
            busy = false;
            question.disabled = false;
            root.querySelectorAll('button').forEach(button => button.disabled = false);
            question.focus();
            status.scrollIntoView({block: 'nearest', behavior: 'smooth'});
        }
    }
    form.addEventListener('submit', event => { event.preventDefault(); ask(question.value); });
    clear.addEventListener('click', () => { history.length = 0; messages.replaceChildren(); status.textContent = ''; question.focus(); });
    fetch(root.dataset.endpoint).then(response => response.ok ? response.json() : Promise.reject()).then(data => {
        for (const text of data.suggestions) {
            const button = document.createElement('button');
            button.type = 'button';
            button.textContent = text;
            button.addEventListener('click', () => ask(text));
            suggestions.append(button);
        }
    }).catch(() => {});
})();
