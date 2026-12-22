/* ============================================================================
 * B3 AI Trader — Barra Vertical de Estudos & Régua Ponto-a-Ponto
 * Módulo open-source (Apache 2.0) construído sobre a API pública do
 * TradingView Lightweight Charts v4.2.0 (timeToCoordinate / logicalToCoordinate
 * / priceToCoordinate + CrosshairMode.Magnet).
 *
 * Ferramentas incluídas:
 *   - cursor  (Esc) : Navegar / zoom / pan / selecionar e deletar (Del)
 *   - ruler   (M)   : Régua ponto-a-ponto (Δ preço, pts, %, bps, R$/US$, barras, tempo)
 *   - trend   (T)   : Linha de tendência (LTA/LTB)
 *   - ray     (R)   : Raio (semirreta infinita)
 *   - hline   (H)   : Linha horizontal (suporte/resistência com tag de preço)
 *   - vline   (V)   : Linha vertical (marco temporal)
 *   - channel (C)   : Canal paralelo (3 pontos + linha média)
 *   - rect    (B)   : Retângulo / zona de liquidez
 *   - fib     (F)   : Retração de Fibonacci (0% a 100% com preços)
 * Controles:
 *   - Cor ativa, Ímã OHLC, Ocultar/Mostrar, Desfazer (Ctrl+Z), Limpar ativo
 * ============================================================================ */
(function () {
    "use strict";

    const STORAGE_KEY = "b3_estudos_graficos_v1";
    const CORES = [
        { hex: "#38bdf8", nome: "Azul" },
        { hex: "#facc15", nome: "Amarelo" },
        { hex: "#00c805", nome: "Verde" },
        { hex: "#ff3b30", nome: "Vermelho" },
        { hex: "#a855f7", nome: "Roxo" },
        { hex: "#e2e8f0", nome: "Branco" },
    ];
    const NIVEIS_FIB = [
        { k: 0, label: "0%", cor: "#94a3b8" },
        { k: 0.236, label: "23,6%", cor: "#f87171" },
        { k: 0.382, label: "38,2%", cor: "#fbbf24" },
        { k: 0.5, label: "50%", cor: "#38bdf8" },
        { k: 0.618, label: "61,8%", cor: "#00c805" },
        { k: 0.786, label: "78,6%", cor: "#a855f7" },
        { k: 1, label: "100%", cor: "#94a3b8" },
    ];

    const state = {
        chart: null,
        container: null,
        canvas: null,
        ctx: null,
        getSeries: () => null,
        getContext: () => ({ ativo: "", tipo: "linha", timeframe: "1m", point: 0, precision: 2, brick: 1 }),
        ferramenta: "cursor",
        corIdx: 0,
        imaAtivo: false,
        oculto: false,
        estudosPorChave: {},
        etiquetasOrdens: [],
        caixasEtiquetas: [],
        arrasteOrdem: null,       // { ordem, yIni, yAtual, precoAtual, alvoTipo }
        arrasteEstudo: null,      // { id, modo, pontoIdx, ... } ajuste de vline/estudos com o mouse
        confirmarFecharKey: null, // chave da etiqueta armada para fechar no 2o clique
        confirmarFecharTimer: null,
        handlersOrdem: { onAlterarOrdem: null, onFecharOrdem: null },
        rascunho: null,     // desenho em andamento { tipo, cor, pontos: [...] }
        reguaFixa: null,    // última medição concluída (temporária na tela)
        hoverPt: null,      // ponto atual sob o mouse { x, y, time, logical, price }
        selecionadoId: null,
        rafPendente: false,
        vinculado: false,
    };

    function carregarStorage() {
        try {
            const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
            if (raw && typeof raw === "object") state.estudosPorChave = raw;
        } catch (e) {
            state.estudosPorChave = {};
        }
    }

    function dispararAtualizacao() {
        try {
            window.dispatchEvent(new CustomEvent("b3-estudos-atualizados"));
        } catch (e) {}
    }

    function salvarStorage() {
        try {
            localStorage.setItem(STORAGE_KEY, JSON.stringify(state.estudosPorChave));
        } catch (e) {}
        dispararAtualizacao();
    }

    function chaveAtual() {
        const ctx = state.getContext() || {};
        const ativo = String(ctx.ativo || "").toUpperCase();
        const modo = ctx.tipo === "renko" ? "renko" : "tempo";
        return `${ativo}|${modo}`;
    }

    function listaEstudos() {
        const k = chaveAtual();
        if (!Array.isArray(state.estudosPorChave[k])) state.estudosPorChave[k] = [];
        return state.estudosPorChave[k];
    }

    function corAtual() {
        return CORES[state.corIdx % CORES.length].hex;
    }

    function ehB3(ativo) {
        return /^(WIN|IND|WDO|DOL|BIT)/.test(String(ativo || "").toUpperCase());
    }

    function ehDolarB3(ativo) {
        return /^(WDO|DOL)/.test(String(ativo || "").toUpperCase());
    }

    function ehIndiceB3(ativo) {
        return /^(WIN|IND)/.test(String(ativo || "").toUpperCase());
    }

    function fmtNum(v, casas) {
        if (!isFinite(v)) return "--";
        return v.toLocaleString("pt-BR", { minimumFractionDigits: casas, maximumFractionDigits: casas });
    }

    function fmtPreco(v, ctx) {
        const prec = Math.max(0, Math.min(6, Number(ctx.precision ?? 2)));
        return fmtNum(v, prec);
    }

    function fmtDuracao(seg) {
        const s = Math.max(0, Math.round(Math.abs(seg)));
        if (s < 60) return `${s}s`;
        const m = Math.floor(s / 60);
        if (m < 60) return `${m}m`;
        const h = Math.floor(m / 60);
        const rm = m % 60;
        if (h < 24) return rm ? `${h}h ${rm}m` : `${h}h`;
        const d = Math.floor(h / 24);
        const rh = h % 24;
        return rh ? `${d}d ${rh}h` : `${d}d`;
    }

    function estimarFinanceiro(ativo, deltaPreco, ctx) {
        const sym = String(ativo || "").toUpperCase();
        const sinal = deltaPreco >= 0 ? "+" : "-";
        const absDelta = Math.abs(deltaPreco);
        if (ehIndiceB3(sym)) {
            const brl = absDelta * 0.2;
            return `${sinal}R$ ${fmtNum(brl, 2)} (1 ctr)`;
        }
        if (ehDolarB3(sym)) {
            const brl = absDelta * 10.0;
            return `${sinal}R$ ${fmtNum(brl, 2)} (1 ctr)`;
        }
        if (sym === "XAUUSD") {
            // Lote padrão do projeto: 0.01 (1 oz) -> 1 USD por $1 de variação
            return `${sinal}US$ ${fmtNum(absDelta * 1.0, 2)} (0.01)`;
        }
        if (/^(EUR|GBP|AUD|NZD|USD|CAD|CHF).{3}$/.test(sym)) {
            // 0.1 lote = 10.000 unidades
            if (sym.endsWith("USD")) {
                return `${sinal}US$ ${fmtNum(absDelta * 10000, 2)} (0.1)`;
            }
            const ref = Number(ctx.lastPrice) || 1;
            if (ref > 0) {
                return `${sinal}US$ ${fmtNum((absDelta / ref) * 10000, 2)} (0.1)`;
            }
        }
        return null;
    }

    function formatarDistanciaPontos(ativo, deltaPreco, ctx) {
        const sym = String(ativo || "").toUpperCase();
        const sinal = deltaPreco >= 0 ? "+" : "-";
        const absD = Math.abs(deltaPreco);
        if (ehIndiceB3(sym)) return `${sinal}${fmtNum(absD, 0)} pts`;
        if (ehDolarB3(sym)) return `${sinal}${fmtNum(absD, 1)} pts`;
        const pt = Number(ctx.point);
        if (isFinite(pt) && pt > 0 && pt < 1) {
            const pts = Math.round(absD / pt);
            return `${sinal}${fmtNum(pts, 0)} pts`;
        }
        return `${sinal}${fmtPreco(absD, ctx)}`;
    }

    // ---------- Conversão coordenada <-> preço/tempo/lógico ----------
    function capturarPonto(mouseX, mouseY, paramOpcional) {
        const chart = state.chart;
        const series = state.getSeries();
        if (!chart || !series) return null;
        const ts = chart.timeScale();
        const logical = ts.coordinateToLogical(mouseX);
        const time = (paramOpcional && paramOpcional.time !== undefined)
            ? paramOpcional.time
            : ts.coordinateToTime(mouseX);
        let price = series.coordinateToPrice(mouseY);

        // Quando o ímã OHLC estiver ligado, gruda no OHLC mais próximo da barra
        if (state.imaAtivo && paramOpcional && paramOpcional.seriesData) {
            const datum = paramOpcional.seriesData.get(series);
            if (datum && typeof datum === "object") {
                const candidatos = [];
                ["open", "high", "low", "close", "value"].forEach((k) => {
                    if (typeof datum[k] === "number" && isFinite(datum[k])) candidatos.push(datum[k]);
                });
                if (candidatos.length && isFinite(price)) {
                    let melhor = candidatos[0];
                    let menorDist = Math.abs(melhor - price);
                    for (let i = 1; i < candidatos.length; i++) {
                        const d = Math.abs(candidatos[i] - price);
                        if (d < menorDist) { menorDist = d; melhor = candidatos[i]; }
                    }
                    price = melhor;
                }
            }
        }

        if (price === null || !isFinite(price)) return null;
        return {
            x: mouseX,
            y: mouseY,
            time: typeof time === "number" ? time : null,
            logical: typeof logical === "number" && isFinite(logical) ? logical : null,
            price: Number(price),
        };
    }

    function pontoParaTela(pt) {
        const chart = state.chart;
        const series = state.getSeries();
        if (!chart || !series || !pt) return null;
        const ts = chart.timeScale();
        const y = series.priceToCoordinate(pt.price);
        if (y === null || !isFinite(y)) return null;
        let x = null;
        const ctx = state.getContext() || {};
        // No Renko os timestamps são sintéticos sequenciais; timeToCoordinate funciona se existir,
        // caso contrário usa logicalToCoordinate (que funciona inclusive fora do range de barras).
        if (ctx.tipo !== "renko" && pt.time !== null && pt.time !== undefined) {
            x = ts.timeToCoordinate(pt.time);
        }
        if ((x === null || !isFinite(x)) && pt.logical !== null && pt.logical !== undefined) {
            x = ts.logicalToCoordinate(pt.logical);
        }
        if ((x === null || !isFinite(x)) && pt.time !== null && pt.time !== undefined) {
            x = ts.timeToCoordinate(pt.time);
        }
        if (x === null || !isFinite(x)) return null;
        return { x, y };
    }

    function areaPlotagem() {
        if (!state.container || !state.chart) return { w: 0, h: 0, plotW: 0, plotH: 0 };
        const w = state.container.clientWidth || 0;
        const h = state.container.clientHeight || 0;
        let psW = 60;
        let tsH = 26;
        try { psW = state.chart.priceScale("right").width() || 60; } catch (e) {}
        try { tsH = state.chart.timeScale().height() || 26; } catch (e) {}
        return { w, h, plotW: Math.max(0, w - psW), plotH: Math.max(0, h - tsH) };
    }

    // ---------- Desenho no Canvas Overlay ----------
    function agendarRedesenho() {
        if (state.rafPendente) return;
        state.rafPendente = true;
        requestAnimationFrame(() => {
            state.rafPendente = false;
            desenharTudo();
        });
    }

    function desenharMarcador(ctx2d, x, y, cor, destaque = false) {
        ctx2d.save();
        ctx2d.beginPath();
        ctx2d.arc(x, y, destaque ? 5 : 3.5, 0, Math.PI * 2);
        ctx2d.fillStyle = "#121212";
        ctx2d.fill();
        ctx2d.lineWidth = 2;
        ctx2d.strokeStyle = cor;
        ctx2d.stroke();
        ctx2d.restore();
    }

    function desenharPillTexto(ctx2d, x, y, texto, bg, fg = "#ffffff") {
        ctx2d.save();
        ctx2d.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
        const m = ctx2d.measureText(texto);
        const padX = 5, h = 16;
        const w = m.width + padX * 2;
        ctx2d.fillStyle = bg;
        ctx2d.beginPath();
        if (ctx2d.roundRect) ctx2d.roundRect(x, y - h / 2, w, h, 3);
        else ctx2d.rect(x, y - h / 2, w, h);
        ctx2d.fill();
        ctx2d.fillStyle = fg;
        ctx2d.textBaseline = "middle";
        ctx2d.fillText(texto, x + padX, y + 0.5);
        ctx2d.restore();
    }

    function desenharRegua(ctx2d, p1, p2, area, infoCtx, ehPrevia) {
        const a = pontoParaTela(p1);
        const b = pontoParaTela(p2);
        if (!a || !b) return;

        const deltaPreco = p2.price - p1.price;
        const alta = deltaPreco >= 0;
        const cor = alta ? "#00c805" : "#ff3b30";
        const corFundo = alta ? "rgba(0, 200, 5, 0.13)" : "rgba(255, 59, 48, 0.14)";
        const corBorda = alta ? "rgba(0, 200, 5, 0.65)" : "rgba(255, 59, 48, 0.70)";

        const rx = Math.min(a.x, b.x);
        const ry = Math.min(a.y, b.y);
        const rw = Math.abs(b.x - a.x);
        const rh = Math.abs(b.y - a.y);

        // Retângulo sombreado entre A e B
        ctx2d.save();
        ctx2d.fillStyle = corFundo;
        ctx2d.fillRect(rx, ry, rw, rh);
        ctx2d.strokeStyle = corBorda;
        ctx2d.lineWidth = 1;
        ctx2d.setLineDash([4, 3]);
        ctx2d.strokeRect(rx, ry, rw, rh);

        // Linha diagonal ponto-a-ponto
        ctx2d.setLineDash([]);
        ctx2d.strokeStyle = cor;
        ctx2d.lineWidth = 1.8;
        ctx2d.beginPath();
        ctx2d.moveTo(a.x, a.y);
        ctx2d.lineTo(b.x, b.y);
        ctx2d.stroke();

        // Setas nos eixos (horizontal no centro Y e vertical no centro X)
        const midX = (a.x + b.x) / 2;
        const midY = (a.y + b.y) / 2;
        ctx2d.strokeStyle = corBorda;
        ctx2d.lineWidth = 1;
        ctx2d.beginPath();
        ctx2d.moveTo(a.x, midY); ctx2d.lineTo(b.x, midY);
        ctx2d.moveTo(midX, a.y); ctx2d.lineTo(midX, b.y);
        ctx2d.stroke();
        ctx2d.restore();

        desenharMarcador(ctx2d, a.x, a.y, cor, true);
        desenharMarcador(ctx2d, b.x, b.y, cor, true);

        // Métricas ponto-a-ponto
        const pct = p1.price ? (deltaPreco / p1.price) * 100 : 0;
        const bps = pct * 100;
        const ptsTxt = formatarDistanciaPontos(infoCtx.ativo, deltaPreco, infoCtx);
        const sinal = deltaPreco >= 0 ? "+" : "";
        const linha1 = `${ptsTxt}  (${sinal}${fmtNum(pct, 2)}% · ${sinal}${fmtNum(bps, 1)} bps)`;

        const barras = (p1.logical !== null && p2.logical !== null)
            ? Math.abs(Math.round(p2.logical - p1.logical))
            : null;
        const tempoSeg = (p1.time !== null && p2.time !== null && infoCtx.tipo !== "renko")
            ? Math.abs(p2.time - p1.time)
            : null;

        const partesLinha2 = [];
        if (infoCtx.tipo === "renko" && infoCtx.brick > 0) {
            const blocos = Math.abs(deltaPreco) / infoCtx.brick;
            partesLinha2.push(`${fmtNum(blocos, 1)} bloco(s)`);
        }
        if (barras !== null) {
            partesLinha2.push(`${barras} ${infoCtx.tipo === "renko" ? "tijolo(s)" : "barra(s)"}`);
        }
        if (tempoSeg !== null && tempoSeg > 0) {
            partesLinha2.push(fmtDuracao(tempoSeg));
        }
        const fin = estimarFinanceiro(infoCtx.ativo, deltaPreco, infoCtx);
        if (fin) partesLinha2.push(fin);

        const linha2 = partesLinha2.join(" · ");
        const linha3 = `${fmtPreco(p1.price, infoCtx)} → ${fmtPreco(p2.price, infoCtx)}${ehPrevia ? "  (clique para fixar)" : ""}`;

        // Cartão de medição posicionado sem sair da área visível
        ctx2d.save();
        ctx2d.font = "700 11px ui-monospace, SFMono-Regular, Menlo, monospace";
        const w1 = ctx2d.measureText(linha1).width;
        ctx2d.font = "500 10px ui-monospace, SFMono-Regular, Menlo, monospace";
        const w2 = linha2 ? ctx2d.measureText(linha2).width : 0;
        const w3 = ctx2d.measureText(linha3).width;
        const boxW = Math.max(w1, w2, w3) + 18;
        const linhas = linha2 ? [linha1, linha2, linha3] : [linha1, linha3];
        const boxH = linhas.length * 16 + 12;

        let bx = midX - boxW / 2;
        let by = alta ? (ry - boxH - 10) : (ry + rh + 10);
        if (by < 8) by = ry + rh + 10;
        if (by + boxH > area.plotH - 8) by = Math.max(8, ry - boxH - 10);
        bx = Math.max(8, Math.min(area.plotW - boxW - 8, bx));

        ctx2d.fillStyle = "rgba(18, 18, 18, 0.94)";
        ctx2d.strokeStyle = cor;
        ctx2d.lineWidth = 1.25;
        ctx2d.beginPath();
        if (ctx2d.roundRect) ctx2d.roundRect(bx, by, boxW, boxH, 6);
        else ctx2d.rect(bx, by, boxW, boxH);
        ctx2d.fill();
        ctx2d.stroke();

        ctx2d.textBaseline = "top";
        ctx2d.font = "700 11px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx2d.fillStyle = cor;
        ctx2d.fillText(linha1, bx + 9, by + 7);

        let cy = by + 23;
        ctx2d.font = "500 10px ui-monospace, SFMono-Regular, Menlo, monospace";
        if (linha2) {
            ctx2d.fillStyle = "#e2e8f0";
            ctx2d.fillText(linha2, bx + 9, cy);
            cy += 16;
        }
        ctx2d.fillStyle = "#9aa0a6";
        ctx2d.fillText(linha3, bx + 9, cy);
        ctx2d.restore();
    }

    function desenharEstudo(ctx2d, estudo, area, infoCtx, ehPrevia = false) {
        const cor = estudo.cor || "#38bdf8";
        const selecionado = estudo.id && estudo.id === state.selecionadoId;
        const lw = selecionado ? 2.5 : 1.6;
        const pts = estudo.pontos || [];

        if (estudo.tipo === "ruler" && pts.length >= 2) {
            desenharRegua(ctx2d, pts[0], pts[1], area, infoCtx, ehPrevia);
            return;
        }

        if (estudo.tipo === "hline" && pts.length >= 1) {
            const series = state.getSeries();
            if (!series) return;
            const y = series.priceToCoordinate(pts[0].price);
            if (y === null || !isFinite(y)) return;
            ctx2d.save();
            ctx2d.strokeStyle = cor;
            ctx2d.lineWidth = lw;
            if (selecionado) ctx2d.setLineDash([]);
            ctx2d.beginPath();
            ctx2d.moveTo(0, y);
            ctx2d.lineTo(area.plotW, y);
            ctx2d.stroke();
            ctx2d.restore();
            const txt = fmtPreco(pts[0].price, infoCtx);
            desenharPillTexto(ctx2d, 8, y, txt, cor, "#0b0b0b");
            return;
        }

        if (estudo.tipo === "vline" && pts.length >= 1) {
            const p = pontoParaTela(pts[0]);
            if (!p) return;
            ctx2d.save();
            ctx2d.strokeStyle = cor;
            ctx2d.lineWidth = lw;
            ctx2d.setLineDash([4, 4]);
            ctx2d.beginPath();
            ctx2d.moveTo(p.x, 0);
            ctx2d.lineTo(p.x, area.plotH);
            ctx2d.stroke();
            ctx2d.restore();
            return;
        }

        if ((estudo.tipo === "trend" || estudo.tipo === "ray") && pts.length >= 2) {
            const a = pontoParaTela(pts[0]);
            const b = pontoParaTela(pts[1]);
            if (!a || !b) return;
            let ex = b.x, ey = b.y;
            if (estudo.tipo === "ray") {
                const dx = b.x - a.x, dy = b.y - a.y;
                if (Math.hypot(dx, dy) > 1e-3) {
                    const mult = Math.max(area.plotW, area.plotH) * 3 / Math.hypot(dx, dy);
                    ex = a.x + dx * mult;
                    ey = a.y + dy * mult;
                }
            }
            ctx2d.save();
            ctx2d.strokeStyle = cor;
            ctx2d.lineWidth = lw;
            ctx2d.beginPath();
            ctx2d.moveTo(a.x, a.y);
            ctx2d.lineTo(ex, ey);
            ctx2d.stroke();
            ctx2d.restore();
            desenharMarcador(ctx2d, a.x, a.y, cor, selecionado);
            desenharMarcador(ctx2d, b.x, b.y, cor, selecionado);
            return;
        }

        if (estudo.tipo === "rect" && pts.length >= 2) {
            const a = pontoParaTela(pts[0]);
            const b = pontoParaTela(pts[1]);
            if (!a || !b) return;
            const rx = Math.min(a.x, b.x), ry = Math.min(a.y, b.y);
            const rw = Math.abs(b.x - a.x), rh = Math.abs(b.y - a.y);
            ctx2d.save();
            ctx2d.fillStyle = cor + "22";
            ctx2d.strokeStyle = cor;
            ctx2d.lineWidth = lw;
            ctx2d.fillRect(rx, ry, rw, rh);
            ctx2d.strokeRect(rx, ry, rw, rh);
            ctx2d.restore();
            desenharMarcador(ctx2d, a.x, a.y, cor, selecionado);
            desenharMarcador(ctx2d, b.x, b.y, cor, selecionado);
            return;
        }

        if (estudo.tipo === "channel" && pts.length >= 2) {
            const a = pontoParaTela(pts[0]);
            const b = pontoParaTela(pts[1]);
            if (!a || !b) return;
            ctx2d.save();
            ctx2d.strokeStyle = cor;
            ctx2d.lineWidth = lw;
            ctx2d.beginPath();
            ctx2d.moveTo(a.x, a.y);
            ctx2d.lineTo(b.x, b.y);
            ctx2d.stroke();
            if (pts.length >= 3) {
                const c = pontoParaTela(pts[2]);
                if (c) {
                    const dx = b.x - a.x, dy = b.y - a.y;
                    // Projeção vertical/perpendicular simples do ponto C em relação à linha AB
                    const t = dx !== 0 ? ((c.x - a.x) / dx) : 0;
                    const yNaBase = a.y + dy * t;
                    const offsetY = c.y - yNaBase;
                    const a2 = { x: a.x, y: a.y + offsetY };
                    const b2 = { x: b.x, y: b.y + offsetY };
                    // Preenchimento do canal
                    ctx2d.fillStyle = cor + "1c";
                    ctx2d.beginPath();
                    ctx2d.moveTo(a.x, a.y);
                    ctx2d.lineTo(b.x, b.y);
                    ctx2d.lineTo(b2.x, b2.y);
                    ctx2d.lineTo(a2.x, a2.y);
                    ctx2d.closePath();
                    ctx2d.fill();
                    // Linha paralela
                    ctx2d.beginPath();
                    ctx2d.moveTo(a2.x, a2.y);
                    ctx2d.lineTo(b2.x, b2.y);
                    ctx2d.stroke();
                    // Linha média tracejada
                    ctx2d.setLineDash([4, 4]);
                    ctx2d.globalAlpha = 0.7;
                    ctx2d.beginPath();
                    ctx2d.moveTo(a.x, a.y + offsetY / 2);
                    ctx2d.lineTo(b.x, b.y + offsetY / 2);
                    ctx2d.stroke();
                    ctx2d.globalAlpha = 1;
                    ctx2d.setLineDash([]);
                    desenharMarcador(ctx2d, c.x, c.y, cor, selecionado);
                }
            }
            ctx2d.restore();
            desenharMarcador(ctx2d, a.x, a.y, cor, selecionado);
            desenharMarcador(ctx2d, b.x, b.y, cor, selecionado);
            return;
        }

        if (estudo.tipo === "fib" && pts.length >= 2) {
            const a = pontoParaTela(pts[0]);
            const b = pontoParaTela(pts[1]);
            const series = state.getSeries();
            if (!a || !b || !series) return;
            const x1 = Math.min(a.x, b.x);
            const x2 = Math.max(a.x, b.x, x1 + 90);
            const pIni = pts[0].price;
            const pFim = pts[1].price;
            const diff = pFim - pIni;

            ctx2d.save();
            // Linha guia diagonal tracejada
            ctx2d.strokeStyle = "rgba(148,163,184,0.45)";
            ctx2d.setLineDash([3, 3]);
            ctx2d.lineWidth = 1;
            ctx2d.beginPath();
            ctx2d.moveTo(a.x, a.y);
            ctx2d.lineTo(b.x, b.y);
            ctx2d.stroke();
            ctx2d.setLineDash([]);

            let prevY = null;
            NIVEIS_FIB.forEach((nv, idx) => {
                const precoNv = pFim - diff * nv.k;
                const y = series.priceToCoordinate(precoNv);
                if (y === null || !isFinite(y)) return;
                if (prevY !== null && idx % 2 === 1) {
                    ctx2d.fillStyle = nv.cor + "12";
                    ctx2d.fillRect(x1, Math.min(prevY, y), x2 - x1, Math.abs(y - prevY));
                }
                prevY = y;
                ctx2d.strokeStyle = nv.cor;
                ctx2d.lineWidth = nv.k === 0.5 || nv.k === 0.618 ? 1.5 : 1;
                ctx2d.beginPath();
                ctx2d.moveTo(x1, y);
                ctx2d.lineTo(x2, y);
                ctx2d.stroke();

                ctx2d.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
                ctx2d.fillStyle = nv.cor;
                ctx2d.textBaseline = "bottom";
                ctx2d.fillText(`${nv.label} (${fmtPreco(precoNv, infoCtx)})`, x1 + 4, y - 2);
            });
            ctx2d.restore();
            desenharMarcador(ctx2d, a.x, a.y, cor, selecionado);
            desenharMarcador(ctx2d, b.x, b.y, cor, selecionado);
        }
    }

    function estimarFinanceiroLote(ativo, deltaPreco, lote, ctx) {
        const sym = String(ativo || "").toUpperCase();
        const lt = Number(lote);
        if (!isFinite(lt) || lt <= 0) return estimarFinanceiro(ativo, deltaPreco, ctx);
        const sinal = deltaPreco >= 0 ? "+" : "-";
        const absDelta = Math.abs(deltaPreco);
        if (ehIndiceB3(sym)) return `${sinal}R$ ${fmtNum(absDelta * 0.2 * lt, 2)}`;
        if (ehDolarB3(sym)) return `${sinal}R$ ${fmtNum(absDelta * 10.0 * lt, 2)}`;
        if (sym === "XAUUSD") return `${sinal}US$ ${fmtNum(absDelta * 100.0 * lt, 2)}`;
        if (/^(EUR|GBP|AUD|NZD|USD|CAD|CHF).{3}$/.test(sym)) {
            if (sym.endsWith("USD")) return `${sinal}US$ ${fmtNum(absDelta * 100000.0 * lt, 2)}`;
            const ref = Number(ctx.lastPrice) || 1;
            if (ref > 0) return `${sinal}US$ ${fmtNum((absDelta / ref) * 100000.0 * lt, 2)}`;
        }
        return null;
    }

    function desenharEtiquetasOrdensEsquerda(ctx2d, area) {
        const series = state.getSeries();
        const lista = state.etiquetasOrdens;
        state.caixasEtiquetas = [];
        if (!series || !Array.isArray(lista) || !lista.length) return;

        const itens = [];
        for (let i = 0; i < lista.length; i++) {
            const it = lista[i];
            if (!it || !it.label || !isFinite(it.price)) continue;
            const y = series.priceToCoordinate(it.price);
            if (y === null || !isFinite(y) || y < -12 || y > area.plotH + 12) continue;
            itens.push({ ...it, y });
        }
        if (!itens.length) return;

        // Ordena de cima para baixo para evitar sobreposicao na lateral esquerda
        itens.sort((a, b) => a.y - b.y);
        ctx2d.save();
        ctx2d.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
        const colocados = [];
        for (let i = 0; i < itens.length; i++) {
            const it = itens[i];
            const cor = it.color || "#a3e635";
            const temTickets = Array.isArray(it.tickets) && it.tickets.length > 0;
            const ehSimulada = Boolean(it.simulada);
            const podeFechar = (temTickets && (it.tipo === "ENTRADA" || it.tipo === "SL" || it.tipo === "TP"))
                || (ehSimulada && it.tipo === "ENTRADA");
            const chaveItem = it.chave || `${it.tipo || ""}-${(it.tickets || []).join(",")}`;
            const armadoFechar = podeFechar && state.confirmarFecharKey === chaveItem;
            const txtArmado = it.tipo === "ENTRADA" ? "FECHAR?" : "REMOVER?";
            const closeW = podeFechar ? (armadoFechar ? 52 : 18) : 0;
            const padL = 8;
            const padR = 6;
            const h = 18;
            const triW = 11;
            const txtW = Math.ceil(ctx2d.measureText(it.label).width);
            const w = triW + txtW + padL + padR + closeW;
            const yClamped = Math.max(h / 2 + 2, Math.min(area.plotH - h / 2 - 2, it.y));
            let x = 6;

            for (let j = 0; j < colocados.length; j++) {
                const c = colocados[j];
                if (Math.abs(yClamped - c.y) < h + 1 && x < c.x + c.w + 4 && x + w > c.x - 4) {
                    x = c.x + c.w + 4;
                }
            }
            if (x + w > area.plotW - 8) {
                x = 6;
            }

            // Etiqueta discreta: fundo escuro translucido + filete lateral + borda fina + botao X vetorial nitido
            const topY = yClamped - h / 2;
            ctx2d.fillStyle = "rgba(10, 10, 10, 0.94)";
            ctx2d.beginPath();
            if (ctx2d.roundRect) ctx2d.roundRect(x, topY, w, h, 4);
            else ctx2d.rect(x, topY, w, h);
            ctx2d.fill();

            ctx2d.strokeStyle = cor;
            ctx2d.globalAlpha = 0.85;
            ctx2d.lineWidth = 1.1;
            ctx2d.stroke();

            ctx2d.globalAlpha = 1;

            // Indicador de lado (estilo Profit Chart): triangulo p/ cima (compra) ou p/ baixo (venda)
            // apenas em etiquetas de entrada; etiquetas neutras (Stop, TP, PARCIAL, exaustao, BE...)
            // usam um marcador neutro (ponto). A direcao vem da cor ou do campo explicito de lado.
            const ladoExplicito = String(it.lado || it.side || "").toUpperCase();
            const temLadoExplicito = ladoExplicito === "COMPRA" || ladoExplicito === "BUY"
                || ladoExplicito === "VENDA" || ladoExplicito === "SELL";
            const corEntrada = cor === "#a3e635" || cor === "#00c805"
                || cor === "#ef4444" || cor === "#ff3b30";
            const ehEntrada = it.tipo === "ENTRADA" || corEntrada
                || (temLadoExplicito && (it.tipo == null || it.tipo === undefined));

            let ehCompra = false;
            if (temLadoExplicito) {
                ehCompra = (ladoExplicito === "COMPRA" || ladoExplicito === "BUY");
            } else if (cor === "#a3e635" || cor === "#00c805") {
                ehCompra = true;
            } else if (cor === "#ef4444" || cor === "#ff3b30") {
                ehCompra = false;
            } else {
                const ehVendaTok = /\bV\b|VENDA|SELL/i.test(it.label);
                const ehCompraTok = /\bC\b|COMPRA|BUY/i.test(it.label);
                ehCompra = ehCompraTok && !ehVendaTok;
            }

            const tx = x + 4;
            const ty = yClamped;
            const tr = 4;
            ctx2d.fillStyle = cor;
            if (ehEntrada) {
                ctx2d.beginPath();
                if (ehCompra) {
                    ctx2d.moveTo(tx, ty - tr);
                    ctx2d.lineTo(tx - tr, ty + tr);
                    ctx2d.lineTo(tx + tr, ty + tr);
                } else {
                    ctx2d.moveTo(tx, ty + tr);
                    ctx2d.lineTo(tx - tr, ty - tr);
                    ctx2d.lineTo(tx + tr, ty - tr);
                }
                ctx2d.closePath();
                ctx2d.fill();
            } else {
                // Marcador neutro (ponto) para etiquetas sem direcao de entrada
                ctx2d.beginPath();
                ctx2d.arc(tx, ty, 3, 0, Math.PI * 2);
                ctx2d.fill();
            }

            ctx2d.fillStyle = cor;
            ctx2d.textBaseline = "middle";
            ctx2d.fillText(it.label, x + triW + padL - 3, yClamped + 0.5);

            let closeBox = null;
            if (podeFechar) {
                const cx = x + w - closeW;
                closeBox = { x: cx, y: topY, w: closeW, h };
                // Fundo vermelho discreto (ou forte quando armado para confirmar)
                ctx2d.fillStyle = armadoFechar ? "rgba(239, 68, 68, 0.95)" : "rgba(239, 68, 68, 0.24)";
                ctx2d.fillRect(cx, topY + 0.8, closeW - 0.8, h - 1.6);
                // Linha divisoria fina antes do X
                ctx2d.strokeStyle = "rgba(255, 255, 255, 0.22)";
                ctx2d.lineWidth = 0.8;
                ctx2d.beginPath();
                ctx2d.moveTo(cx, topY + 1);
                ctx2d.lineTo(cx, topY + h - 1);
                ctx2d.stroke();

                if (armadoFechar) {
                    ctx2d.fillStyle = "#ffffff";
                    ctx2d.font = "700 9px ui-monospace, SFMono-Regular, Menlo, monospace";
                    ctx2d.textAlign = "center";
                    ctx2d.fillText(txtArmado, cx + closeW / 2, yClamped + 0.5);
                    ctx2d.textAlign = "left";
                    ctx2d.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
                } else {
                    // X vetorial pixel-perfect (nunca falha por fonte)
                    const mxX = cx + closeW / 2;
                    const myX = yClamped;
                    const r = 3.5;
                    ctx2d.strokeStyle = "#fca5a5";
                    ctx2d.lineWidth = 1.6;
                    ctx2d.lineCap = "round";
                    ctx2d.beginPath();
                    ctx2d.moveTo(mxX - r, myX - r);
                    ctx2d.lineTo(mxX + r, myX + r);
                    ctx2d.moveTo(mxX + r, myX - r);
                    ctx2d.lineTo(mxX - r, myX + r);
                    ctx2d.stroke();
                }
            }
            ctx2d.globalAlpha = 1;

            colocados.push({ x, y: yClamped, w, h });
            if (temTickets || podeFechar) {
                state.caixasEtiquetas.push({
                    x, y: topY, w, h, lineY: it.y,
                    closeBox,
                    podeArrastar: temTickets,
                    chave: chaveItem,
                    item: it,
                });
            }
        }
        ctx2d.restore();
    }

    function desenharPreviaArrasteOrdem(ctx2d, area, infoCtx) {
        const arr = state.arrasteOrdem;
        if (!arr || !isFinite(arr.yAtual) || !isFinite(arr.precoAtual)) return;
        const series = state.getSeries();
        const ehSl = arr.alvoTipo === "SL";
        const cor = ehSl ? "#facc15" : "#00c805";
        const y = Math.max(4, Math.min(area.plotH - 4, arr.yAtual));
        const ent = Number(arr.ordem.precoEntrada || arr.ordem.price || 0);
        const ehCompra = String(arr.ordem.lado || "").toUpperCase() === "COMPRA";
        const deltaFav = ent > 0 ? (arr.precoAtual - ent) * (ehCompra ? 1 : -1) : 0;

        ctx2d.save();
        // Faixa sutil ligando a entrada ao novo nivel
        if (series && ent > 0) {
            const yEnt = series.priceToCoordinate(ent);
            if (yEnt !== null && isFinite(yEnt)) {
                ctx2d.fillStyle = ehSl ? "rgba(250, 204, 21, 0.08)" : "rgba(0, 200, 5, 0.08)";
                ctx2d.fillRect(0, Math.min(yEnt, y), area.plotW, Math.abs(y - yEnt));
            }
        }

        // Linha guia horizontal destacada
        ctx2d.strokeStyle = cor;
        ctx2d.lineWidth = 1.6;
        ctx2d.setLineDash([6, 4]);
        ctx2d.beginPath();
        ctx2d.moveTo(0, y);
        ctx2d.lineTo(area.plotW, y);
        ctx2d.stroke();
        ctx2d.setLineDash([]);

        // Etiqueta informativa com preco, distancia e financeiro estimado
        const ptsTxt = ent > 0 ? formatarDistanciaPontos(infoCtx.ativo, deltaFav, infoCtx) : "";
        const finTxt = ent > 0 ? estimarFinanceiroLote(infoCtx.ativo, deltaFav, arr.ordem.lote, infoCtx) : null;
        const qtdT = (arr.ordem.tickets || []).length;
        const tagQtd = qtdT > 1 ? ` (${qtdT} pernas)` : "";
        const partes = [
            `${ehSl ? "STOP" : "ALVO (TP)"}${tagQtd} · ${fmtPreco(arr.precoAtual, infoCtx)}`,
            ptsTxt,
            finTxt,
            "Solte p/ aplicar · Esc cancela",
        ].filter(Boolean);
        const texto = partes.join("  |  ");

        ctx2d.font = "700 10px ui-monospace, SFMono-Regular, Menlo, monospace";
        const tw = Math.ceil(ctx2d.measureText(texto).width) + 14;
        const th = 20;
        const bx = Math.max(8, Math.min(area.plotW - tw - 8, 12));
        const by = y > th + 10 ? (y - th - 4) : (y + 4);
        ctx2d.fillStyle = "rgba(18, 18, 18, 0.94)";
        ctx2d.strokeStyle = cor;
        ctx2d.lineWidth = 1.2;
        ctx2d.beginPath();
        if (ctx2d.roundRect) ctx2d.roundRect(bx, by, tw, th, 4);
        else ctx2d.rect(bx, by, tw, th);
        ctx2d.fill();
        ctx2d.stroke();

        ctx2d.fillStyle = cor;
        ctx2d.textBaseline = "middle";
        ctx2d.fillText(texto, bx + 7, by + th / 2 + 0.5);
        ctx2d.restore();
    }

    function desenharTudo() {
        const canvas = state.canvas;
        const container = state.container;
        if (!canvas || !container || !state.ctx) return;
        const area = areaPlotagem();
        const dpr = window.devicePixelRatio || 1;
        const tw = Math.max(1, Math.round(area.w * dpr));
        const th = Math.max(1, Math.round(area.h * dpr));
        if (canvas.width !== tw || canvas.height !== th) {
            canvas.width = tw;
            canvas.height = th;
            canvas.style.width = `${area.w}px`;
            canvas.style.height = `${area.h}px`;
        }
        const ctx2d = state.ctx;
        ctx2d.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx2d.clearRect(0, 0, area.w, area.h);
        if (!state.chart || !state.getSeries() || area.plotW <= 0 || area.plotH <= 0) return;

        // Recorta na área útil (não sobrepõe o eixo de preço nem o eixo de tempo)
        ctx2d.save();
        ctx2d.beginPath();
        ctx2d.rect(0, 0, area.plotW, area.plotH);
        ctx2d.clip();

        const infoCtx = state.getContext() || {};
        desenharEtiquetasOrdensEsquerda(ctx2d, area);
        desenharPreviaArrasteOrdem(ctx2d, area, infoCtx);
        if (!state.oculto) {
            const lista = listaEstudos();
            for (let i = 0; i < lista.length; i++) {
                desenharEstudo(ctx2d, lista[i], area, infoCtx, false);
            }
        }
        if (state.reguaFixa && state.reguaFixa.chave === chaveAtual()) {
            desenharEstudo(ctx2d, state.reguaFixa, area, infoCtx, false);
        }
        if (state.rascunho && state.hoverPt) {
            const previa = {
                tipo: state.rascunho.tipo,
                cor: state.rascunho.cor,
                pontos: [...state.rascunho.pontos, state.hoverPt],
            };
            desenharEstudo(ctx2d, previa, area, infoCtx, true);
        }
        ctx2d.restore();
    }

    // ---------- Hit-test para selecionar/deletar estudo no modo Cursor ----------
    function distPontoSegmento(px, py, x1, y1, x2, y2) {
        const dx = x2 - x1, dy = y2 - y1;
        const len2 = dx * dx + dy * dy;
        if (len2 === 0) return Math.hypot(px - x1, py - y1);
        const t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / len2));
        return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
    }

    function encontrarEstudoProximo(mx, my) {
        if (state.oculto) return null;
        const lista = listaEstudos();
        const series = state.getSeries();
        const area = areaPlotagem();
        const limiar = 9;
        for (let i = lista.length - 1; i >= 0; i--) {
            const e = lista[i];
            const pts = e.pontos || [];
            if (e.tipo === "hline" && pts.length >= 1 && series) {
                const y = series.priceToCoordinate(pts[0].price);
                if (y !== null && Math.abs(my - y) <= limiar) return e.id;
            } else if (e.tipo === "vline" && pts.length >= 1) {
                const p = pontoParaTela(pts[0]);
                if (p && Math.abs(mx - p.x) <= limiar) return e.id;
            } else if ((e.tipo === "trend" || e.tipo === "ray" || e.tipo === "channel") && pts.length >= 2) {
                const a = pontoParaTela(pts[0]), b = pontoParaTela(pts[1]);
                if (a && b && distPontoSegmento(mx, my, a.x, a.y, b.x, b.y) <= limiar) return e.id;
                if (e.tipo === "channel" && pts.length >= 3) {
                    const c = pontoParaTela(pts[2]);
                    if (c && Math.hypot(mx - c.x, my - c.y) <= limiar + 4) return e.id;
                }
            } else if ((e.tipo === "rect" || e.tipo === "fib") && pts.length >= 2) {
                const a = pontoParaTela(pts[0]), b = pontoParaTela(pts[1]);
                if (a && b) {
                    const rx1 = Math.min(a.x, b.x), rx2 = Math.max(a.x, b.x);
                    const ry1 = Math.min(a.y, b.y), ry2 = Math.max(a.y, b.y);
                    const pertoBorda =
                        (mx >= rx1 - limiar && mx <= rx2 + limiar && (Math.abs(my - ry1) <= limiar || Math.abs(my - ry2) <= limiar)) ||
                        (my >= ry1 - limiar && my <= ry2 + limiar && (Math.abs(mx - rx1) <= limiar || Math.abs(mx - rx2) <= limiar));
                    if (pertoBorda) return e.id;
                }
            }
        }
        return null;
    }

    // ---------- Ajuste interativo de estudos (arrastar vline, hline, pontos e linhas) ----------
    function ehTipoRenko() {
        const ctx = state.getContext() || {};
        return ctx.tipo === "renko";
    }

    function capturarXChart(mx) {
        const ts = state.chart && state.chart.timeScale();
        if (!ts) return { logical: null, time: null };
        let logical = null, time = null;
        try {
            const l = ts.coordinateToLogical(mx);
            if (typeof l === "number" && isFinite(l)) logical = l;
        } catch (e) {}
        if (!ehTipoRenko()) {
            try {
                const t = ts.coordinateToTime(mx);
                if (typeof t === "number" && isFinite(t)) time = t;
            } catch (e) {}
        }
        return { logical, time };
    }

    function capturarYChart(my) {
        const s = state.getSeries();
        if (!s) return null;
        try {
            const p = s.coordinateToPrice(my);
            return (p !== null && isFinite(p)) ? Number(p) : null;
        } catch (e) { return null; }
    }

    function alvoArrasteEstudo(mx, my) {
        if (state.oculto || !state.chart || !state.getSeries()) return null;
        const area = areaPlotagem();
        if (mx < 0 || mx > area.plotW || my < 0 || my > area.plotH) return null;
        const lista = listaEstudos();
        const series = state.getSeries();
        const limiar = 11;
        for (let i = lista.length - 1; i >= 0; i--) {
            const e = lista[i];
            const pts = Array.isArray(e.pontos) ? e.pontos : [];
            if (!pts.length) continue;
            if (e.tipo === "vline") {
                const p = pontoParaTela(pts[0]);
                if (p && Math.abs(mx - p.x) <= 9) return { estudo: e, modo: "x", pontoIdx: 0 };
                continue;
            }
            if (e.tipo === "hline") {
                const y = series.priceToCoordinate(pts[0].price);
                if (y !== null && isFinite(y) && Math.abs(my - y) <= 9) return { estudo: e, modo: "y", pontoIdx: 0 };
                continue;
            }
            for (let j = 0; j < pts.length; j++) {
                const p = pontoParaTela(pts[j]);
                if (p && Math.hypot(mx - p.x, my - p.y) <= limiar + 1) {
                    return { estudo: e, modo: "xy", pontoIdx: j };
                }
            }
            if ((e.tipo === "trend" || e.tipo === "ray" || e.tipo === "channel") && pts.length >= 2) {
                const a = pontoParaTela(pts[0]), b = pontoParaTela(pts[1]);
                if (a && b && distPontoSegmento(mx, my, a.x, a.y, b.x, b.y) <= limiar) {
                    return { estudo: e, modo: "mover", pontoIdx: -1 };
                }
                if (e.tipo === "channel" && pts.length >= 3) {
                    const c = pontoParaTela(pts[2]);
                    if (c && Math.hypot(mx - c.x, my - c.y) <= limiar + 4) return { estudo: e, modo: "xy", pontoIdx: 2 };
                }
            }
            if ((e.tipo === "rect" || e.tipo === "fib") && pts.length >= 2) {
                const a = pontoParaTela(pts[0]), b = pontoParaTela(pts[1]);
                if (a && b) {
                    const x1 = Math.min(a.x, b.x), x2 = Math.max(a.x, b.x);
                    const y1 = Math.min(a.y, b.y), y2 = Math.max(a.y, b.y);
                    if (mx >= x1 && mx <= x2 && my >= y1 && my <= y2) return { estudo: e, modo: "mover", pontoIdx: -1 };
                }
            }
        }
        return null;
    }

    function cursorParaAlvoEstudo(alvo) {
        if (!alvo) return "";
        if (alvo.modo === "x") return "ew-resize";
        if (alvo.modo === "y") return "ns-resize";
        if (alvo.modo === "mover") return "move";
        return "grab";
    }

    function iniciarArrasteEstudo(alvo, mx, my, ev) {
        const e = alvo.estudo;
        const area = areaPlotagem();
        const xc = Math.max(0, Math.min(area.plotW, mx));
        const yc = Math.max(0, Math.min(area.plotH, my));
        const px = capturarXChart(xc);
        const pr = capturarYChart(yc);
        state.selecionadoId = e.id;
        state.arrasteEstudo = {
            id: e.id,
            modo: alvo.modo,
            pontoIdx: alvo.pontoIdx,
            mxIni: mx,
            myIni: my,
            logicalIni: px.logical,
            timeIni: px.time,
            priceIni: pr,
            pontosOriginais: JSON.parse(JSON.stringify(e.pontos || [])),
        };
        if (ev) { ev.stopPropagation(); ev.preventDefault(); }
        if (state.chart) {
            state.chart.applyOptions({
                handleScroll: { mouseWheel: true, pressedMouseMove: false, horzTouchDrag: false, vertTouchDrag: false },
            });
        }
        if (state.container) state.container.style.cursor = cursorParaAlvoEstudo(alvo);
        atualizarToolbarUI();
        agendarRedesenho();
    }

    function cancelarArrasteEstudo() {
        const arr = state.arrasteEstudo;
        if (!arr) return false;
        const est = listaEstudos().find((e) => e.id === arr.id);
        if (est) est.pontos = JSON.parse(JSON.stringify(arr.pontosOriginais || []));
        state.arrasteEstudo = null;
        aplicarModoInteracaoChart();
        agendarRedesenho();
        return true;
    }

    function atualizarArrasteEstudo(mx, my) {
        const arr = state.arrasteEstudo;
        if (!arr) return;
        const est = listaEstudos().find((e) => e.id === arr.id);
        if (!est) return;
        const area = areaPlotagem();
        const xc = Math.max(0, Math.min(area.plotW, mx));
        const yc = Math.max(0, Math.min(area.plotH, my));
        const px = capturarXChart(xc);
        const pr = capturarYChart(yc);
        const orig = arr.pontosOriginais || [];
        if (!orig.length) return;
        if (arr.modo === "mover") {
            const dl = (px.logical !== null && arr.logicalIni !== null) ? (px.logical - arr.logicalIni) : null;
            const dt = (px.time !== null && arr.timeIni !== null) ? (px.time - arr.timeIni) : null;
            const dp = (pr !== null && arr.priceIni !== null) ? (pr - arr.priceIni) : null;
            est.pontos = orig.map((pt) => {
                const novo = { ...pt };
                if (novo.time !== null && novo.time !== undefined && dt !== null) novo.time += dt;
                if (novo.logical !== null && novo.logical !== undefined && dl !== null) novo.logical += dl;
                if (novo.price !== null && novo.price !== undefined && dp !== null) novo.price = Number(novo.price) + dp;
                return novo;
            });
        } else {
            const idx = Math.max(0, Math.min(orig.length - 1, arr.pontoIdx));
            const novo = { ...orig[idx] };
            if (arr.modo === "x" || arr.modo === "xy") {
                if (px.logical !== null) novo.logical = px.logical;
                if (!ehTipoRenko()) {
                    if (px.time !== null) novo.time = px.time;
                    else if (px.logical !== null) novo.time = null;
                }
            }
            if ((arr.modo === "y" || arr.modo === "xy") && pr !== null) novo.price = pr;
            const copia = orig.map((p) => ({ ...p }));
            copia[idx] = novo;
            est.pontos = copia;
        }
        agendarRedesenho();
    }

    // ---------- Interação com o gráfico ----------
    function pontosNecessarios(tipo) {
        if (tipo === "hline" || tipo === "vline") return 1;
        if (tipo === "channel") return 3;
        return 2; // ruler, trend, ray, rect, fib
    }

    function aplicarModoInteracaoChart() {
        if (!state.chart) return;
        const desenhando = state.ferramenta !== "cursor";
        state.chart.applyOptions({
            crosshair: {
                mode: state.imaAtivo
                    ? LightweightCharts.CrosshairMode.Magnet
                    : LightweightCharts.CrosshairMode.Normal,
            },
            handleScroll: {
                mouseWheel: true,
                pressedMouseMove: !desenhando,
                horzTouchDrag: !desenhando,
                vertTouchDrag: !desenhando,
            },
        });
        if (state.container) {
            state.container.style.cursor = desenhando ? "crosshair" : "";
        }
    }

    function lidarCliqueGrafico(param) {
        if (!param || !param.point) return;
        const area = areaPlotagem();
        if (param.point.x < 0 || param.point.x > area.plotW || param.point.y < 0 || param.point.y > area.plotH) {
            return;
        }

        // Atalho rápido: Shift + Clique no modo cursor ativa régua instantânea
        let ferramentaUsada = state.ferramenta;
        const shiftPressionado = Boolean(param.sourceEvent && param.sourceEvent.shiftKey);
        if (ferramentaUsada === "cursor" && (shiftPressionado || (state.rascunho && state.rascunho.tipo === "ruler"))) {
            ferramentaUsada = "ruler";
        }

        if (ferramentaUsada === "cursor") {
            const hit = encontrarEstudoProximo(param.point.x, param.point.y);
            state.selecionadoId = hit;
            if (!hit && state.reguaFixa) {
                state.reguaFixa = null;
            }
            atualizarToolbarUI();
            agendarRedesenho();
            return;
        }

        const pt = capturarPonto(param.point.x, param.point.y, param);
        if (!pt) return;

        const qtd = pontosNecessarios(ferramentaUsada);
        if (qtd === 1) {
            const novo = {
                id: `est-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
                tipo: ferramentaUsada,
                cor: corAtual(),
                pontos: [pt],
            };
            listaEstudos().push(novo);
            salvarStorage();
            state.selecionadoId = novo.id;
            atualizarToolbarUI();
            agendarRedesenho();
            return;
        }

        if (!state.rascunho || state.rascunho.tipo !== ferramentaUsada) {
            if (ferramentaUsada === "ruler") state.reguaFixa = null;
            state.rascunho = { tipo: ferramentaUsada, cor: corAtual(), pontos: [pt] };
            state.hoverPt = pt;
            agendarRedesenho();
            return;
        }

        state.rascunho.pontos.push(pt);
        if (state.rascunho.pontos.length >= qtd) {
            const finalizado = {
                id: `est-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
                tipo: state.rascunho.tipo,
                cor: state.rascunho.cor,
                pontos: state.rascunho.pontos.slice(),
            };
            state.rascunho = null;
            if (finalizado.tipo === "ruler") {
                finalizado.chave = chaveAtual();
                state.reguaFixa = finalizado;
            } else {
                listaEstudos().push(finalizado);
                salvarStorage();
                state.selecionadoId = finalizado.id;
            }
            atualizarToolbarUI();
        }
        agendarRedesenho();
    }

    function lidarMovimentoGrafico(param) {
        if (!param || !param.point) {
            if (state.rascunho) agendarRedesenho();
            return;
        }
        if (state.rascunho) {
            const pt = capturarPonto(param.point.x, param.point.y, param);
            if (pt) {
                state.hoverPt = pt;
                agendarRedesenho();
            }
        }
    }

    // ---------- Ações da barra de ferramentas ----------
    function selecionarFerramenta(nome) {
        state.ferramenta = nome || "cursor";
        state.rascunho = null;
        if (state.ferramenta !== "cursor") state.selecionadoId = null;
        if (state.ferramenta === "cursor") {
            // mantém reguaFixa até clique fora ou Esc
        }
        aplicarModoInteracaoChart();
        atualizarToolbarUI();
        agendarRedesenho();
    }

    function ciclarCor() {
        state.corIdx = (state.corIdx + 1) % CORES.length;
        if (state.selecionadoId) {
            const item = listaEstudos().find((e) => e.id === state.selecionadoId);
            if (item) {
                item.cor = corAtual();
                salvarStorage();
            }
        }
        atualizarToolbarUI();
        agendarRedesenho();
    }

    function alternarIma() {
        state.imaAtivo = !state.imaAtivo;
        aplicarModoInteracaoChart();
        atualizarToolbarUI();
    }

    function alternarVisibilidade() {
        state.oculto = !state.oculto;
        atualizarToolbarUI();
        agendarRedesenho();
        dispararAtualizacao();
    }

    function desfazer() {
        if (state.rascunho) {
            state.rascunho = null;
            agendarRedesenho();
            return;
        }
        if (state.reguaFixa && state.reguaFixa.chave === chaveAtual()) {
            state.reguaFixa = null;
            agendarRedesenho();
            return;
        }
        const lista = listaEstudos();
        if (lista.length) {
            const rem = lista.pop();
            if (rem && rem.id === state.selecionadoId) state.selecionadoId = null;
            salvarStorage();
            atualizarToolbarUI();
            agendarRedesenho();
        }
    }

    function deletarSelecionado() {
        if (!state.selecionadoId) return false;
        const lista = listaEstudos();
        const idx = lista.findIndex((e) => e.id === state.selecionadoId);
        if (idx >= 0) {
            lista.splice(idx, 1);
            state.selecionadoId = null;
            salvarStorage();
            atualizarToolbarUI();
            agendarRedesenho();
            return true;
        }
        return false;
    }

    function limparAtivo() {
        state.rascunho = null;
        state.reguaFixa = null;
        state.selecionadoId = null;
        state.estudosPorChave[chaveAtual()] = [];
        salvarStorage();
        atualizarToolbarUI();
        agendarRedesenho();
    }

    function atualizarToolbarUI() {
        const bar = document.getElementById("yf-studies-toolbar");
        if (!bar) return;
        bar.querySelectorAll("[data-tool]").forEach((btn) => {
            const ativa = btn.dataset.tool === state.ferramenta;
            btn.classList.toggle("active", ativa);
        });
        const btnIma = bar.querySelector('[data-action="magnet"]');
        if (btnIma) btnIma.classList.toggle("active", state.imaAtivo);
        const btnOcultar = bar.querySelector('[data-action="toggle-hide"]');
        if (btnOcultar) btnOcultar.classList.toggle("active", state.oculto);
        const dotCor = document.getElementById("study-color-dot");
        if (dotCor) dotCor.style.background = corAtual();
        const btnCor = bar.querySelector('[data-action="color"]');
        if (btnCor) btnCor.title = `Cor do estudo: ${CORES[state.corIdx % CORES.length].nome} (clique para trocar)`;
        const badgeCount = document.getElementById("study-count-badge");
        if (badgeCount) {
            const n = listaEstudos().length;
            badgeCount.textContent = n > 0 ? String(n) : "";
            badgeCount.style.display = n > 0 ? "flex" : "none";
        }
    }

    // ---------- Atalhos de teclado ----------
    function instalarAtalhos() {
        document.addEventListener("keydown", (ev) => {
            const tag = (ev.target && ev.target.tagName || "").toUpperCase();
            if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (ev.target && ev.target.isContentEditable)) {
                return;
            }
            if (ev.key === "Escape") {
                if (state.arrasteEstudo) {
                    cancelarArrasteEstudo();
                    return;
                }
                if (state.arrasteOrdem) {
                    state.arrasteOrdem = null;
                    aplicarModoInteracaoChart();
                    agendarRedesenho();
                    return;
                }
                if (state.confirmarFecharKey) {
                    state.confirmarFecharKey = null;
                    agendarRedesenho();
                    return;
                }
                if (state.rascunho || state.reguaFixa || state.ferramenta !== "cursor" || state.selecionadoId) {
                    state.rascunho = null;
                    state.reguaFixa = null;
                    state.selecionadoId = null;
                    selecionarFerramenta("cursor");
                }
                return;
            }
            if ((ev.key === "Delete" || ev.key === "Backspace") && state.selecionadoId) {
                ev.preventDefault();
                deletarSelecionado();
                return;
            }
            if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "z") {
                ev.preventDefault();
                desfazer();
                return;
            }
            if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
            const mapa = {
                m: "ruler",
                t: "trend",
                r: "ray",
                h: "hline",
                v: "vline",
                c: "channel",
                b: "rect",
                f: "fib",
            };
            const k = ev.key.toLowerCase();
            if (mapa[k]) {
                ev.preventDefault();
                selecionarFerramenta(state.ferramenta === mapa[k] ? "cursor" : mapa[k]);
            }
        });
    }

    // ---------- Hit-test e arraste interativo de ordens (SL/TP e botao X) ----------
    function hitTestOrdem(mx, my) {
        const area = areaPlotagem();
        if (mx < 0 || mx > area.plotW || my < 0 || my > area.plotH) return null;
        // 1) Prioridade para clique no botao X de fechar
        for (let i = state.caixasEtiquetas.length - 1; i >= 0; i--) {
            const c = state.caixasEtiquetas[i];
            if (c.closeBox && mx >= c.closeBox.x && mx <= c.closeBox.x + c.closeBox.w && my >= c.closeBox.y && my <= c.closeBox.y + c.closeBox.h) {
                return { tipoHit: "CLOSE", caixa: c };
            }
        }
        // 2) Clique dentro da etiqueta da ordem
        for (let i = state.caixasEtiquetas.length - 1; i >= 0; i--) {
            const c = state.caixasEtiquetas[i];
            if (!c.podeArrastar) continue;
            if (mx >= c.x && mx <= c.x + c.w && my >= c.y && my <= c.y + c.h) {
                return { tipoHit: "DRAG", caixa: c };
            }
        }
        // 3) Clique sobre a linha horizontal da ordem (±6 px em Y)
        let melhor = null;
        let melhorDist = 7;
        for (let i = 0; i < state.caixasEtiquetas.length; i++) {
            const c = state.caixasEtiquetas[i];
            if (!c.podeArrastar) continue;
            const d = Math.abs(my - c.lineY);
            if (d <= melhorDist) {
                melhorDist = d;
                melhor = c;
            }
        }
        if (melhor) return { tipoHit: "DRAG", caixa: melhor };
        return null;
    }

    function resolverTipoAlvoArraste(ordem, precoAtual) {
        if (ordem.tipo === "SL") return "SL";
        if (ordem.tipo === "TP") return "TP";
        const ent = Number(ordem.precoEntrada || ordem.price || 0);
        const ehCompra = String(ordem.lado || "").toUpperCase() === "COMPRA";
        if (ehCompra) return precoAtual < ent ? "SL" : "TP";
        return precoAtual > ent ? "SL" : "TP";
    }

    function instalarArrasteOrdens(container) {
        if (!container) return;

        const coordsLocais = (ev) => {
            const r = container.getBoundingClientRect();
            return { mx: ev.clientX - r.left, my: ev.clientY - r.top };
        };

        container.addEventListener("pointerdown", (ev) => {
            if (ev.button !== 0 || state.ferramenta !== "cursor") return;
            const { mx, my } = coordsLocais(ev);
            const hit = hitTestOrdem(mx, my);
            if (!hit) {
                if (state.confirmarFecharKey) {
                    state.confirmarFecharKey = null;
                    agendarRedesenho();
                }
                const alvoEstudo = alvoArrasteEstudo(mx, my);
                if (alvoEstudo) iniciarArrasteEstudo(alvoEstudo, mx, my, ev);
                return;
            }
            ev.stopPropagation();
            ev.preventDefault();

            if (hit.tipoHit === "CLOSE") {
                const chave = hit.caixa.chave;
                if (state.confirmarFecharKey === chave) {
                    state.confirmarFecharKey = null;
                    if (state.confirmarFecharTimer) clearTimeout(state.confirmarFecharTimer);
                    agendarRedesenho();
                    if (state.handlersOrdem.onFecharOrdem) {
                        state.handlersOrdem.onFecharOrdem(hit.caixa.item);
                    }
                } else {
                    state.confirmarFecharKey = chave;
                    if (state.confirmarFecharTimer) clearTimeout(state.confirmarFecharTimer);
                    state.confirmarFecharTimer = setTimeout(() => {
                        state.confirmarFecharKey = null;
                        agendarRedesenho();
                    }, 3500);
                    agendarRedesenho();
                }
                return;
            }

            // Inicia arraste de SL / TP
            const series = state.getSeries();
            if (!series) return;
            const precoIni = series.coordinateToPrice(my);
            if (precoIni === null || !isFinite(precoIni)) return;
            state.arrasteOrdem = {
                ordem: hit.caixa.item,
                yIni: my,
                yAtual: my,
                precoAtual: Number(precoIni),
                alvoTipo: resolverTipoAlvoArraste(hit.caixa.item, Number(precoIni)),
            };
            if (state.chart) {
                state.chart.applyOptions({
                    handleScroll: { mouseWheel: true, pressedMouseMove: false, horzTouchDrag: false, vertTouchDrag: false },
                });
            }
            container.style.cursor = "ns-resize";
            agendarRedesenho();
        }, { capture: true });

        container.addEventListener("pointermove", (ev) => {
            if (state.arrasteOrdem || state.arrasteEstudo || state.ferramenta !== "cursor") return;
            const { mx, my } = coordsLocais(ev);
            const hit = hitTestOrdem(mx, my);
            if (hit) {
                container.style.cursor = hit.tipoHit === "CLOSE" ? "pointer" : "ns-resize";
                return;
            }
            const alvo = alvoArrasteEstudo(mx, my);
            container.style.cursor = alvo ? cursorParaAlvoEstudo(alvo) : "";
        });

        window.addEventListener("pointermove", (ev) => {
            if (!state.arrasteEstudo) return;
            const { mx, my } = coordsLocais(ev);
            atualizarArrasteEstudo(mx, my);
        });

        window.addEventListener("pointerup", () => {
            if (!state.arrasteEstudo) return;
            const arr = state.arrasteEstudo;
            state.arrasteEstudo = null;
            aplicarModoInteracaoChart();
            const est = listaEstudos().find((e) => e.id === arr.id);
            if (!est) { agendarRedesenho(); return; }
            state.selecionadoId = est.id;
            salvarStorage();
            atualizarToolbarUI();
            agendarRedesenho();
        });

        window.addEventListener("pointermove", (ev) => {
            if (!state.arrasteOrdem) return;
            const series = state.getSeries();
            if (!series) return;
            const { my } = coordsLocais(ev);
            const area = areaPlotagem();
            const yClamped = Math.max(4, Math.min(area.plotH - 4, my));
            const preco = series.coordinateToPrice(yClamped);
            if (preco === null || !isFinite(preco)) return;
            state.arrasteOrdem.yAtual = yClamped;
            state.arrasteOrdem.precoAtual = Number(preco);
            state.arrasteOrdem.alvoTipo = resolverTipoAlvoArraste(state.arrasteOrdem.ordem, Number(preco));
            agendarRedesenho();
        });

        window.addEventListener("pointerup", () => {
            if (!state.arrasteOrdem) return;
            const arr = state.arrasteOrdem;
            state.arrasteOrdem = null;
            aplicarModoInteracaoChart();
            agendarRedesenho();
            if (Math.abs(arr.yAtual - arr.yIni) < 6) return;
            if (!isFinite(arr.precoAtual) || arr.precoAtual <= 0) return;
            if (state.handlersOrdem.onAlterarOrdem) {
                state.handlersOrdem.onAlterarOrdem({
                    ordem: arr.ordem,
                    alvoTipo: arr.alvoTipo,
                    preco: arr.precoAtual,
                });
            }
        });
    }

    // ---------- Sobreposição dos estudos na janela dedicada do MACD ----------
    function desenharSobreposicaoMacd(ctx2d, opts) {
        const area = areaPlotagem();
        const canvas = opts && opts.canvas;
        const yfChart = opts && opts.yfChart;
        const altura = Number(opts && opts.altura) || 0;
        if (!ctx2d || !canvas || !yfChart || altura <= 0 || state.oculto) return;
        if (!state.chart || !state.getSeries() || area.plotW <= 0 || area.plotH <= 0) return;
        const lista = listaEstudos();
        if (!lista.length) return;
        const rectChart = yfChart.getBoundingClientRect();
        const rectCanvas = canvas.getBoundingClientRect();
        const offX = rectChart.left - rectCanvas.left;
        const paneW = Number(opts && opts.paneW) > 0 ? Number(opts.paneW) : rectChart.width;
        if (!isFinite(offX) || paneW <= 0) return;
        const escalaY = altura / area.plotH;
        const mx = (x) => offX + x;
        const my = (y) => y * escalaY;
        const series = state.getSeries();
        ctx2d.save();
        ctx2d.beginPath();
        ctx2d.rect(offX, 0, paneW, altura);
        ctx2d.clip();
        lista.forEach((e) => {
            if (!e || !Array.isArray(e.pontos) || !e.pontos.length) return;
            const pts = e.pontos;
            const cor = e.cor || "#38bdf8";
            const sel = e.id && e.id === state.selecionadoId;
            ctx2d.strokeStyle = cor;
            ctx2d.fillStyle = cor + "22";
            ctx2d.lineWidth = sel ? 2 : 1.3;
            ctx2d.setLineDash([]);
            if (e.tipo === "vline") {
                const p = pontoParaTela(pts[0]);
                if (!p) return;
                ctx2d.save();
                ctx2d.setLineDash([4, 4]);
                ctx2d.lineWidth = sel ? 2 : 1.4;
                ctx2d.beginPath();
                ctx2d.moveTo(mx(p.x), 0);
                ctx2d.lineTo(mx(p.x), altura);
                ctx2d.stroke();
                ctx2d.restore();
                return;
            }
            if (e.tipo === "hline") {
                const y = series.priceToCoordinate(pts[0].price);
                if (y === null || !isFinite(y)) return;
                ctx2d.save();
                ctx2d.setLineDash([4, 4]);
                ctx2d.beginPath();
                ctx2d.moveTo(offX, my(y));
                ctx2d.lineTo(offX + paneW, my(y));
                ctx2d.stroke();
                ctx2d.restore();
                return;
            }
            if ((e.tipo === "trend" || e.tipo === "ray" || e.tipo === "ruler") && pts.length >= 2) {
                const a = pontoParaTela(pts[0]), b = pontoParaTela(pts[1]);
                if (!a || !b) return;
                let ex = b.x, ey = b.y;
                if (e.tipo === "ray") {
                    const dx = b.x - a.x, dy = b.y - a.y;
                    if (Math.hypot(dx, dy) > 1e-3) {
                        const mult = Math.max(area.plotW, area.plotH) * 3 / Math.hypot(dx, dy);
                        ex = a.x + dx * mult;
                        ey = a.y + dy * mult;
                    }
                }
                ctx2d.beginPath();
                ctx2d.moveTo(mx(a.x), my(a.y));
                ctx2d.lineTo(mx(ex), my(ey));
                ctx2d.stroke();
                return;
            }
            if (e.tipo === "rect" && pts.length >= 2) {
                const a = pontoParaTela(pts[0]), b = pontoParaTela(pts[1]);
                if (!a || !b) return;
                const x1 = mx(Math.min(a.x, b.x)), x2 = mx(Math.max(a.x, b.x));
                const y1 = my(Math.min(a.y, b.y)), y2 = my(Math.max(a.y, b.y));
                ctx2d.fillRect(x1, y1, x2 - x1, y2 - y1);
                ctx2d.strokeRect(x1, y1, x2 - x1, y2 - y1);
                return;
            }
            if (e.tipo === "channel" && pts.length >= 2) {
                const a = pontoParaTela(pts[0]), b = pontoParaTela(pts[1]);
                if (!a || !b) return;
                ctx2d.beginPath();
                ctx2d.moveTo(mx(a.x), my(a.y));
                ctx2d.lineTo(mx(b.x), my(b.y));
                ctx2d.stroke();
                if (pts.length >= 3) {
                    const c = pontoParaTela(pts[2]);
                    if (c) {
                        const dx = b.x - a.x, dy = b.y - a.y;
                        const t = dx !== 0 ? ((c.x - a.x) / dx) : 0;
                        const offsetY = c.y - (a.y + dy * t);
                        ctx2d.beginPath();
                        ctx2d.moveTo(mx(a.x), my(a.y + offsetY));
                        ctx2d.lineTo(mx(b.x), my(b.y + offsetY));
                        ctx2d.stroke();
                        ctx2d.save();
                        ctx2d.setLineDash([4, 4]);
                        ctx2d.globalAlpha = 0.7;
                        ctx2d.beginPath();
                        ctx2d.moveTo(mx(a.x), my(a.y + offsetY / 2));
                        ctx2d.lineTo(mx(b.x), my(b.y + offsetY / 2));
                        ctx2d.stroke();
                        ctx2d.restore();
                    }
                }
                return;
            }
            if (e.tipo === "fib" && pts.length >= 2) {
                const a = pontoParaTela(pts[0]), b = pontoParaTela(pts[1]);
                if (!a || !b) return;
                const x1 = mx(Math.min(a.x, b.x)), x2 = mx(Math.max(a.x, b.x, Math.min(a.x, b.x) + 90));
                const pIni = Number(pts[0].price), pFim = Number(pts[1].price);
                const diff = pFim - pIni;
                NIVEIS_FIB.forEach((nv) => {
                    const yv = series.priceToCoordinate(pFim - diff * nv.k);
                    if (yv === null || !isFinite(yv)) return;
                    ctx2d.save();
                    ctx2d.strokeStyle = nv.cor;
                    ctx2d.lineWidth = (nv.k === 0.5 || nv.k === 0.618) ? 1.5 : 1;
                    ctx2d.beginPath();
                    ctx2d.moveTo(x1, my(yv));
                    ctx2d.lineTo(x2, my(yv));
                    ctx2d.stroke();
                    ctx2d.restore();
                });
            }
        });
        ctx2d.restore();
    }

    // ---------- API Pública ----------
    function vincular(chart, container, getSeries, getContext) {
        state.chart = chart;
        state.container = container;
        state.getSeries = getSeries;
        state.getContext = getContext;

        if (!state.canvas && container) {
            let cv = container.querySelector("#yf-studies-canvas");
            if (!cv) {
                cv = document.createElement("canvas");
                cv.id = "yf-studies-canvas";
                cv.style.position = "absolute";
                cv.style.inset = "0";
                cv.style.pointerEvents = "none";
                cv.style.zIndex = "15";
                container.appendChild(cv);
            }
            state.canvas = cv;
            state.ctx = cv.getContext("2d");
        }

        if (!state.vinculado && chart) {
            state.vinculado = true;
            carregarStorage();
            instalarAtalhos();

            chart.subscribeClick(lidarCliqueGrafico);
            chart.subscribeCrosshairMove(lidarMovimentoGrafico);
            chart.timeScale().subscribeVisibleLogicalRangeChange(() => agendarRedesenho());
            chart.timeScale().subscribeSizeChange(() => agendarRedesenho());

            // Redesenha também durante zoom vertical na escala de preço (arraste no eixo Y)
            if (container) {
                instalarArrasteOrdens(container);
                container.addEventListener("wheel", () => agendarRedesenho(), { passive: true });
                container.addEventListener("pointermove", (ev) => {
                    if (ev.buttons > 0) agendarRedesenho();
                }, { passive: true });
                container.addEventListener("dblclick", () => agendarRedesenho(), { passive: true });
                if (typeof ResizeObserver !== "undefined") {
                    new ResizeObserver(() => agendarRedesenho()).observe(container);
                }
            }
        }
        aplicarModoInteracaoChart();
        atualizarToolbarUI();
        agendarRedesenho();
    }

    let ultimaChaveVista = "";
    function notificarAtualizacao() {
        const ch = chaveAtual();
        if (ultimaChaveVista && ch !== ultimaChaveVista) {
            state.rascunho = null;
            state.selecionadoId = null;
        }
        ultimaChaveVista = ch;
        atualizarToolbarUI();
        agendarRedesenho();
        dispararAtualizacao();
    }

    function definirEtiquetasOrdens(lista) {
        state.etiquetasOrdens = Array.isArray(lista) ? lista : [];
        agendarRedesenho();
    }

    function configurarAcoesOrdens(handlers) {
        if (!handlers || typeof handlers !== "object") return;
        state.handlersOrdem.onAlterarOrdem = typeof handlers.onAlterarOrdem === "function" ? handlers.onAlterarOrdem : null;
        state.handlersOrdem.onFecharOrdem = typeof handlers.onFecharOrdem === "function" ? handlers.onFecharOrdem : null;
    }

    window.EstudosChart = {
        vincular,
        notificarAtualizacao,
        redesenhar: agendarRedesenho,
        definirEtiquetasOrdens,
        configurarAcoesOrdens,
        selecionarFerramenta,
        desenharSobreposicaoMacd,
        ciclarCor,
        alternarIma,
        alternarVisibilidade,
        desfazer,
        deletarSelecionado,
        limparAtivo,
    };
})();
