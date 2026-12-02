(() => {
    const launch = document.getElementById('assistant-launch');
    const dialog = document.getElementById('assistant-dialog');
    launch.addEventListener('click', () => {
        if (!dialog.showModal) { location.href = '/assistant/'; return; }
        const frame = dialog.querySelector('iframe');
        if (!frame.src) frame.src = frame.dataset.src;
        dialog.showModal();
    });
    document.getElementById('assistant-close').addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => launch.focus());
})();
