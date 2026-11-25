(() => {
  const dataNode = document.getElementById('business-chart-data');
  const canvas = document.getElementById('business-chart');
  if (!dataNode || !canvas || !window.Chart) return;
  const report = JSON.parse(dataNode.textContent);
  const titleInput = document.getElementById('chart-title-input');
  const title = document.getElementById('chart-title');
  const metricSelect = document.getElementById('chart-metric');
  const levelSelect = document.getElementById('chart-granularity');
  const typeSelect = document.getElementById('chart-type');
  const hindi = document.documentElement.lang === 'hi';
  let chart;
  const colors = ['#14745d', '#e1ad3f', '#4287c5', '#9b6bd3', '#df6d55', '#59a98e', '#7d8ea5', '#bc7b92'];

  function render() {
    const level = levelSelect.value;
    const mode = metricSelect.value;
    const series = report[level] || {labels: [], sales: [], customers: []};
    const values = mode === 'sales' ? series.sales : series.customers;
    const label = mode === 'sales' ? (hindi ? 'बिक्री (₹)' : 'Sales (₹)') : (hindi ? 'नए ग्राहक' : 'New customers');
    const requestedType = typeSelect.value;
    const type = requestedType === 'area' ? 'line' : requestedType;
    const pie = type === 'pie' || type === 'doughnut';
    if (chart) chart.destroy();
    chart = new Chart(canvas, {
      type,
      data: {
        labels: series.labels,
        datasets: [{
          label,
          data: values,
          backgroundColor: pie ? series.labels.map((_, i) => colors[i % colors.length]) : requestedType === 'area' ? 'rgba(20,116,93,.18)' : '#14745d',
          borderColor: pie ? '#fff' : '#14745d',
          borderWidth: pie ? 2 : 2,
          fill: requestedType === 'area',
          tension: .28,
          pointRadius: 3,
        }],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: {legend: {display: pie}, tooltip: {callbacks: {label: item => `${label}: ${mode === 'sales' ? '₹' + Number(item.raw).toFixed(2) : item.raw}`}}},
        scales: pie ? {} : {y: {beginAtZero: true, ticks: {precision: 0}}},
      },
    });
    const customTitle = titleInput.value.trim() || (hindi ? 'व्यवसाय प्रदर्शन' : 'Business performance');
    title.textContent = customTitle;
    try { localStorage.setItem('shopcoin-analytics-title', customTitle); } catch (_) {}
  }

  try {
    const savedTitle = localStorage.getItem('shopcoin-analytics-title');
    if (savedTitle) titleInput.value = savedTitle;
    else if (hindi) titleInput.value = 'व्यवसाय प्रदर्शन';
  } catch (_) {}
  [titleInput, metricSelect, levelSelect, typeSelect].forEach(control => control.addEventListener(control === titleInput ? 'input' : 'change', render));
  render();
})();
