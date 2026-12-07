// Pure-SVG financial Sankey flow diagram (Stock Meadow-style):
// Income Statement (Revenue -> Costs & Profit), Cash Flow (Cash in, cash out),
// and Balance Sheet (What it owns, what it owes). Zero external deps.
import { el, fmtCompact, theme } from "./util.js";

const SVG_NS = "http://www.w3.org/2000/svg";

function svgEl(tag, attrs = {}, text = null) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== null && v !== undefined) node.setAttribute(k, String(v));
  }
  if (text !== null) node.textContent = text;
  return node;
}

function toneColor(tone, th) {
  if (tone === "pos") return "#059669";
  if (tone === "neg") return "#dc6b5a";
  if (tone === "accent") return th.accent;
  if (tone === "warn") return "#d97706";
  return "#64748b";
}

function layoutColumn(nodes, topY, availH, baseTotal) {
  const valid = (nodes || []).filter((n) => Math.abs(Number(n.value || 0)) > 0);
  if (!valid.length) return [];
  const gap = 10;
  const totalGaps = Math.max(0, (valid.length - 1) * gap);
  const usableH = Math.max(80, availH - totalGaps);
  const denom = Math.max(
    baseTotal || 0,
    valid.reduce((s, n) => s + Math.abs(Number(n.value || 0)), 0)
  );
  // Ensure every node has at least 36px box height for readable label + sub
  const minH = 38;
  const rawHeights = valid.map((n) =>
    Math.max(minH, (Math.abs(Number(n.value || 0)) / denom) * usableH)
  );
  const sumH = rawHeights.reduce((s, h) => s + h, 0);
  const scale = sumH > usableH ? usableH / sumH : 1;

  let curY = topY;
  return valid.map((n, i) => {
    const h = Math.max(30, rawHeights[i] * scale);
    const out = { ...n, y: curY, h, absVal: Math.abs(Number(n.value || 0)) };
    curY += h + gap;
    return out;
  });
}

function ribbonPath(x1, y1a, y1b, x2, y2a, y2b) {
  const mx = (x1 + x2) / 2;
  return [
    `M ${x1} ${y1a}`,
    `C ${mx} ${y1a}, ${mx} ${y2a}, ${x2} ${y2a}`,
    `L ${x2} ${y2b}`,
    `C ${mx} ${y2b}, ${mx} ${y1b}, ${x1} ${y1b}`,
    "Z",
  ].join(" ");
}

export function renderSankey(
  container,
  {
    leftTitle = "",
    rightTitle = "",
    hubLabel = "",
    hubSub = "",
    leftNodes = [],
    rightNodes = [],
    baseValue = null,
    footnote = "",
  }
) {
  container.innerHTML = "";
  const th = theme();
  const W = 860;
  const H = 370;
  const topY = 34;
  const availH = H - topY - 18;

  const base =
    baseValue ||
    Math.max(
      leftNodes.reduce((s, n) => s + Math.abs(n.value || 0), 0),
      rightNodes.reduce((s, n) => s + Math.abs(n.value || 0), 0),
      1
    );

  const lLayout = layoutColumn(leftNodes, topY, availH, base);
  const rLayout = layoutColumn(rightNodes, topY, availH, base);

  if (!lLayout.length && !rLayout.length) {
    container.append(
      el("p", { class: "muted", style: "padding:16px 0" }, "Insufficient statement breakdown for Sankey diagram.")
    );
    return;
  }

  const svg = svgEl("svg", {
    viewBox: `0 0 ${W} ${H}`,
    class: "dossier-sankey-svg",
    role: "img",
    "aria-label": `${hubLabel} flow diagram`,
  });

  if (leftTitle) {
    svg.append(
      svgEl("text", { x: 12, y: 18, fill: th.faint, "font-size": 11, "font-weight": 700 }, leftTitle.toUpperCase())
    );
  }
  if (rightTitle) {
    svg.append(
      svgEl(
        "text",
        { x: W - 12, y: 18, fill: th.faint, "font-size": 11, "font-weight": 700, "text-anchor": "end" },
        rightTitle.toUpperCase()
      )
    );
  }

  const leftX = 12;
  const boxW = 200;
  const hubW = 148;
  const hubX = (W - hubW) / 2;
  const rightX = W - boxW - 12;
  const hubH = 220;
  const hubY = topY + (availH - hubH) / 2;

  // Draw Left -> Hub ribbons
  const lTotal = lLayout.reduce((s, n) => s + n.absVal, 0) || 1;
  let hubInY = hubY + 8;
  const hubInnerH = hubH - 16;
  for (const n of lLayout) {
    const shareH = Math.max(6, (n.absVal / lTotal) * hubInnerH);
    const col = toneColor(n.tone || "pos", th);
    const p = ribbonPath(leftX + boxW, n.y + 3, n.y + n.h - 3, hubX, hubInY, hubInY + shareH);
    svg.append(svgEl("path", { d: p, fill: col, "fill-opacity": "0.24" }));
    hubInY += shareH;
  }

  // Draw Hub -> Right ribbons
  const rTotal = rLayout.reduce((s, n) => s + n.absVal, 0) || 1;
  let hubOutY = hubY + 8;
  for (const n of rLayout) {
    const shareH = Math.max(6, (n.absVal / rTotal) * hubInnerH);
    const col = toneColor(n.tone || "neg", th);
    const p = ribbonPath(hubX + hubW, hubOutY, hubOutY + shareH, rightX, n.y + 3, n.y + n.h - 3);
    svg.append(svgEl("path", { d: p, fill: col, "fill-opacity": "0.24" }));
    hubOutY += shareH;
  }

  // Central Hub Box
  svg.append(
    svgEl("rect", {
      x: hubX,
      y: hubY,
      width: hubW,
      height: hubH,
      rx: 12,
      fill: "#047857",
    })
  );
  svg.append(
    svgEl(
      "text",
      {
        x: hubX + hubW / 2,
        y: hubY + hubH / 2 - 6,
        fill: "#ffffff",
        "font-size": 14,
        "font-weight": 700,
        "text-anchor": "middle",
      },
      hubLabel
    )
  );
  if (hubSub) {
    svg.append(
      svgEl(
        "text",
        {
          x: hubX + hubW / 2,
          y: hubY + hubH / 2 + 14,
          fill: "rgba(255,255,255,0.88)",
          "font-size": 12,
          "font-weight": 500,
          "text-anchor": "middle",
        },
        hubSub
      )
    );
  }

  const drawNodeCards = (layout, x) => {
    for (const n of layout) {
      const col = toneColor(n.tone || "neutral", th);
      svg.append(
        svgEl("rect", {
          x,
          y: n.y,
          width: boxW,
          height: n.h,
          rx: 8,
          fill: th.surface,
          stroke: col,
          "stroke-width": 1.5,
        })
      );
      const pct = base > 0 ? ((n.absVal / base) * 100).toFixed(1) : "0.0";
      const cy = n.y + n.h / 2;
      svg.append(
        svgEl(
          "text",
          {
            x: x + boxW / 2,
            y: cy - 3,
            fill: th.text,
            "font-size": 11.5,
            "font-weight": 600,
            "text-anchor": "middle",
          },
          n.label
        )
      );
      svg.append(
        svgEl(
          "text",
          {
            x: x + boxW / 2,
            y: cy + 12,
            fill: th.faint,
            "font-size": 10.5,
            "text-anchor": "middle",
          },
          `$${fmtCompact(n.absVal)} · ${pct}%`
        )
      );
    }
  };

  drawNodeCards(lLayout, leftX);
  drawNodeCards(rLayout, rightX);

  container.append(svg);
  if (footnote) {
    container.append(el("p", { class: "muted", style: "font-size:12px;margin-top:8px" }, footnote));
  }
}
