document.querySelectorAll('button[data-tour-load]').forEach((button) => {
  button.addEventListener('click', () => {
    const player = button.closest('[data-tour-player]');
    if (!player) return;
    const frame = document.createElement('iframe');
    frame.src = 'https://www.youtube-nocookie.com/embed/pfnjrinmayA?autoplay=1';
    frame.title = button.getAttribute('aria-label');
    frame.allow = 'accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share';
    frame.allowFullscreen = true;
    player.replaceChildren(frame);
    frame.focus();
  });
});

/* Links work without JavaScript. The iframe exists only while the dialog is open. */
const cinema = document.querySelector('dialog.cinema');
if (cinema && cinema.showModal) {
  const title = cinema.querySelector('#film-title');
  cinema.addEventListener('close', () => cinema.querySelector('iframe')?.remove());
  document.querySelectorAll('a[data-tour-load]').forEach(link => {
    link.setAttribute('aria-haspopup', 'dialog');
    link.addEventListener('keydown', event => {
      if (event.key === ' ') {
        event.preventDefault();
        link.click();
      }
    });
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      title.textContent = link.querySelector('strong').textContent;
      const frame = document.createElement('iframe');
      frame.src = 'https://www.youtube-nocookie.com/embed/' + link.dataset.tourLoad + '?autoplay=1';
      frame.title = title.textContent;
      frame.allow = 'autoplay; encrypted-media; picture-in-picture';
      frame.allowFullscreen = true;
      cinema.classList.toggle('vertical', link.classList.contains('upright'));
      cinema.append(frame);
      cinema.showModal();
    });
  });
}
