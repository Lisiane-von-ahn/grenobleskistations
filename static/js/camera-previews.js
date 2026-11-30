document.querySelectorAll('[data-webcam-player]').forEach((player) => {
    const image = player.querySelector('[data-camera-preview]');
    const frame = player.querySelector('iframe');
    const error = player.querySelector('[data-camera-error]');
    const retry = player.querySelector('[data-camera-retry]');
    const fullscreen = player.querySelector('[data-camera-fullscreen]');
    let busy = false;
    if (fullscreen) {
        fullscreen.hidden = !player.requestFullscreen;
        fullscreen.addEventListener('click', async () => {
            try {
                if (document.fullscreenElement === player) await document.exitFullscreen();
                else await player.requestFullscreen();
            } catch (_) {
                fullscreen.hidden = true;
            }
        });
    }
    if (image) {
        const showError = () => {
            busy = false;
            image.closest('.camera-preview').hidden = true;
            error.hidden = false;
            retry.disabled = false;
        };
        image.addEventListener('error', showError);
        image.addEventListener('load', () => {
            busy = false;
            image.closest('.camera-preview').hidden = false;
            error.hidden = true;
            retry.disabled = false;
        });
        if (image.complete && image.naturalWidth === 0) showError();
    }
    if (retry) retry.addEventListener('click', () => {
        if (busy) return;
        if (frame) {
            frame.src = frame.src;
            return;
        }
        if (image) {
            busy = true;
            retry.disabled = true;
            // Reload the original URL so signed provider URLs remain valid.
            const source = image.getAttribute('src');
            image.removeAttribute('src');
            image.src = source;
            // Keep retry usable when a provider never completes the response.
            window.setTimeout(() => { busy = false; retry.disabled = false; }, 15000);
        }
    });
});
