(function () {
  if (typeof Chart === "undefined") {
    return;
  }
  if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    return;
  }
  var node = document.getElementById("dash-chart-data");
  if (!node) {
    return;
  }
  var data;
  try {
    data = JSON.parse(node.textContent || "{}");
  } catch (err) {
    return;
  }

  Chart.defaults.font.family = "Segoe UI, system-ui, sans-serif";
  Chart.defaults.plugins.legend.labels.boxWidth = 10;
  Chart.defaults.plugins.legend.labels.font = { size: 11 };

  function makeChart(id, config) {
    var el = document.getElementById(id);
    if (!el) {
      return;
    }
    config.options = config.options || {};
    config.options.plugins = config.options.plugins || {};
    config.options.plugins.tooltip = config.options.plugins.tooltip || { enabled: true };
    new Chart(el, config);
  }

  var sales = data.sales || [];
  if (sales.length) {
    makeChart("salesChart", {
      type: "line",
      data: {
        labels: sales.map(function (r) { return r.date; }),
        datasets: [
          {
            label: "Invoice",
            data: sales.map(function (r) { return r.invoice_total; }),
            borderColor: "#0284c7",
            backgroundColor: "rgba(2, 132, 199, 0.12)",
            fill: true,
            tension: 0.35,
            pointRadius: 2,
            borderWidth: 2
          },
          {
            label: "POS",
            data: sales.map(function (r) { return r.pos_total; }),
            borderColor: "#7c3aed",
            backgroundColor: "rgba(124, 58, 237, 0.12)",
            fill: true,
            tension: 0.35,
            pointRadius: 2,
            borderWidth: 2
          }
        ]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { position: "bottom" } },
        scales: {
          y: { beginAtZero: true, ticks: { font: { size: 10 } }, grid: { color: "#f3f4f6" } }
        }
      }
    });
  }

  var invoices = data.invoices || [0, 0, 0];
  if (invoices[0] || invoices[1] || invoices[2]) {
    makeChart("invoiceStatusChart", {
      type: "doughnut",
      data: {
        labels: ["Pending", "Partial", "Paid"],
        datasets: [{
          data: invoices,
          backgroundColor: ["#94a3b8", "#f59e0b", "#10b981"],
          borderWidth: 0,
          hoverOffset: 4
        }]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        cutout: "68%",
        plugins: { legend: { position: "bottom" } }
      }
    });
  }

  var products = data.products || [];
  if (products.length) {
    makeChart("topProductsChart", {
      type: "bar",
      data: {
        labels: products.map(function (p) { return p.name; }),
        datasets: [{
          label: "Qty",
          data: products.map(function (p) { return p.total_qty; }),
          backgroundColor: "#6366f1",
          borderRadius: 6
        }]
      },
      options: {
        indexAxis: "y",
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
          x: { beginAtZero: true, grid: { color: "#f3f4f6" } },
          y: { grid: { display: false }, ticks: { font: { size: 10 } } }
        }
      }
    });
  }

  var collections = data.collections || [];
  if (collections.length) {
    makeChart("collectionsChart", {
      type: "bar",
      data: {
        labels: collections.map(function (r) { return r.date; }),
        datasets: [{
          label: "Collected",
          data: collections.map(function (r) { return r.total; }),
          backgroundColor: "#059669",
          borderRadius: 6
        }]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
          x: { ticks: { font: { size: 10 }, maxRotation: 0, autoSkip: true }, grid: { display: false } },
          y: { beginAtZero: true, grid: { color: "#f3f4f6" }, ticks: { font: { size: 10 } } }
        }
      }
    });
  }
})();
