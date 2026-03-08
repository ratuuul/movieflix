const buttons = document.querySelectorAll('.mood-btn');
const resultsEl = document.getElementById('results');
const statusEl = document.getElementById('status');
const resultsHead = document.getElementById('results-head');
const resultsTitle = document.getElementById('results-title');

const escapeHtml = (value='') => value
  .replaceAll('&', '&amp;')
  .replaceAll('<', '&lt;')
  .replaceAll('>', '&gt;')
  .replaceAll('"', '&quot;')
  .replaceAll("'", '&#39;');

async function loadMood(mood) {
  resultsEl.innerHTML = '';
  statusEl.textContent = 'Building your personalized movie stack...';
  resultsHead.classList.add('hidden');

  try {
    const res = await fetch(`/api/recommendations?mood=${encodeURIComponent(mood)}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Failed to fetch recommendations');

    resultsTitle.textContent = `${mood} recommendations`;
    resultsHead.classList.remove('hidden');

    if (!data.recommendations?.length) {
      statusEl.textContent = 'No recommendations found. Try another mood.';
      return;
    }

    data.recommendations.forEach((movie) => {
      const article = document.createElement('article');
      article.className = 'card';
      article.innerHTML = `
        <img src="${escapeHtml(movie.poster || '')}" alt="${escapeHtml(movie.title)} poster" loading="lazy" />
        <div class="card-body">
          <h3>${escapeHtml(movie.title)}</h3>
          <p class="meta">${escapeHtml(movie.year || 'N/A')} · ⭐ ${escapeHtml(String(movie.rating || 'N/A'))}</p>
          <p class="overview">${escapeHtml(movie.overview || 'No overview available.')}</p>
          <p class="why">${escapeHtml(movie.why_recommended || '')}</p>
        </div>
      `;
      resultsEl.appendChild(article);
    });

    statusEl.textContent = `Delivered ${data.recommendations.length} movies.`;
  } catch (err) {
    statusEl.textContent = err.message;
  }
}

buttons.forEach((btn) => {
  btn.addEventListener('click', () => {
    buttons.forEach((b) => b.classList.remove('active'));
    btn.classList.add('active');
    loadMood(btn.dataset.mood);
  });
});

buttons[0]?.click();
