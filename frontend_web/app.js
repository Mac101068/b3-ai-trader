        // Painel e API no mesmo origin (mesma porta): URLs relativas.
        const API_URL = "";
        const WS_URL = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/telemetria`;
        const ATIVOS_OCULTOS = new Set(["USDBRL", "HK50"]);
        // No perfil B3 nao existe seed Forex: a lista vem da config/telemetria (WIN/WDO).
        const PERFIL_B3_LOCAL = location.port === "8001" || location.pathname.startsWith("/b3");
        const ATIVOS_SEED = PERFIL_B3_LOCAL ? [] : ["USTEC", "US500", "USDJPY", "BTCUSD"];
        let ativosConhecidos = ATIVOS_SEED.slice();
        let ORDEM_ATIVOS = ativosConhecidos;
        let autorizadosAtuais = [];
        function garantirAtivo(ativo) {
            ativo = String(ativo || "").trim().toUpperCase();
            if (!ativo || ativo === "DESCONHECIDO" || ATIVOS_OCULTOS.has(ativo)) return "";
            // O painel B3 so aceita contratos da B3 (nunca ativos Forex/cripto).
            if (ehPerfilB3() && !ehAtivoB3(ativo)) return "";
            if (!ativosConhecidos.includes(ativo)) {
                ativosConhecidos.push(ativo);
                ORDEM_ATIVOS = ativosConhecidos;
                try { renderizarAtivosAutorizados(autorizadosAtuais); } catch (e) {}
            }
            return ativo;
        }
        const LIMITE_LOGS = 200;
        const HIST_MAX = 120;
        const VELAS_MAX = 2000;
        // Serie do MACD sombra por tick: mais densa que o M1, mas limitada em memoria.
        const JANELA_TAXA_MS = 10000;
        const LIMITE_SEM_SINAL_MS = 5000;

        let socket;
        const estado = {};
        const historico = {};
        const chegadas = {};
        const recebidoEm = {};
        const ultimoTsEa = {};
        let iaAtualizadaEm = null;
        let iaAtual = null;
        let configAtual = {};
        let controleAtivos = {};
        let camadasDecisoes = {};
        let camadasAbertas = {};
let parciaisManuais = {};
        let mt5Dados = null;
        let giroDados = null;
        let posicoesSimuladas = {};
        let gainsPorAtivo = {};
        let pnlRealizadoUsdTotal = null;
        let ultimoExecutor = null;

        let ativoSelecionado = PERFIL_B3_LOCAL ? "" : "USTEC";
        let timeframeSelecionado = "1m";
        let tipoGraficoSelecionado = "renko";
        // zoom/pan do grafico principal
        let viewXStart = 0;
        let viewXCount = null;
        let zoomY = 1;
        let panY = 0;
        let arrastando = false;
        let arrastoX0 = 0, arrastoY0 = 0, arrastoStart0 = 0, arrastoPanY0 = 0;

        const TIPOS_GRAFICO = ["renko", "candle", "linha"];
        // Tamanho de tijolo padrao por ativo (base WIN 15R=75pts / WDO=10pts / Forex 4.5-6.8 bps).
        const BRICK_SIZE_POR_ATIVO = {
            USTEC: 5, US500: 0.5, BTCUSD: 15, XAUUSD: 3.5,
            USDJPY: 0.09, AUDJPY: 0.09, CADJPY: 0.09,
            AUDUSD: 0.0004, AUDCAD: 0.0005, GBPUSD: 0.0008,
            USDCAD: 0.0007, USDCHF: 0.0005, EURUSD: 0.0006,
            WING27: 75, WINZ26: 75, WDOF27: 3,
        };
        // DESVINCULADO: bloco VISUAL do grafico (salvo apenas no navegador) vs bloco OPERACIONAL do robo (Redis)
        const RENKO_VISUAL_STORAGE_KEY = "b3_renko_visual_v3";
        const RENKO_SUGERIDOS_STORAGE_KEY = "b3_renko_sugeridos_v1";
        let renkoBlocosVisual = {};
        let renkoBlocosRobo = {};
        let renkoBlocosSugeridos = {};
        try {
            const salvoSug = JSON.parse(localStorage.getItem(RENKO_SUGERIDOS_STORAGE_KEY) || "{}");
            if (salvoSug && typeof salvoSug === "object") {
                Object.keys(salvoSug).forEach((k) => {
                    const v = Number(salvoSug[k]);
                    if (isFinite(v) && v > 0) renkoBlocosSugeridos[String(k).toUpperCase()] = v;
                });
            }
        } catch (e) {}
        try {
            const salvo = JSON.parse(localStorage.getItem(RENKO_VISUAL_STORAGE_KEY) || "{}");
            if (salvo && typeof salvo === "object") {
                Object.keys(salvo).forEach((k) => {
                    const v = Number(salvo[k]);
                    if (isFinite(v) && v > 0) renkoBlocosVisual[String(k).toUpperCase()] = v;
                });
            }
        } catch (e) {}
        const estadoRenko = {};

        function precisaoDoAtivo(ativo) {
            const d = estado[ativo || ativoSelecionado] || {};
            const pt = Number(d.point);
            if (isFinite(pt) && pt > 0 && pt < 1) {
                const prec = Math.max(0, Math.min(6, Math.round(-Math.log10(pt))));
                return { precision: prec, minMove: Number(pt.toFixed(prec)) || Math.pow(10, -prec) };
            }
            const sym = String(ativo || ativoSelecionado || "").toUpperCase();
            if (/JPY$/.test(sym)) return { precision: 3, minMove: 0.001 };
            const preco = Number(d.last);
            if (isFinite(preco) && preco > 0 && preco < 20) return { precision: 5, minMove: 0.00001 };
            return { precision: 2, minMove: 0.01 };
        }
        // Usado EXCLUSIVAMENTE para renderizacao visual do grafico Renko
        function brickSizeDoAtivo(ativo) {
            const sym = String(ativo || "").toUpperCase();
            if (renkoBlocosVisual[sym] && renkoBlocosVisual[sym] > 0) return renkoBlocosVisual[sym];
            if (renkoBlocosSugeridos[sym] && renkoBlocosSugeridos[sym] > 0) return renkoBlocosSugeridos[sym];
            if (renkoBlocosRobo[sym] && renkoBlocosRobo[sym] > 0) return renkoBlocosRobo[sym];
            if (BRICK_SIZE_POR_ATIVO[sym]) return BRICK_SIZE_POR_ATIVO[sym];
            const d = estado[sym];
            const pt = d ? Number(d.point) : NaN;
            if (isFinite(pt) && pt > 0) return Number((pt * 10).toFixed(6));
            const preco = d ? Number(d.last) : NaN;
            return isFinite(preco) && preco > 0 ? Number((preco * 0.0005).toFixed(4)) : 1;
        }
        // Bloco OPERACIONAL efetivo do robo (ao vivo no Giro/Auto-Calibrador > medido Lab > config)
        function brickSizeRoboDoAtivo(ativo) {
            const sym = String(ativo || "").toUpperCase();
            const giroAt = (typeof giroDados !== "undefined" && giroDados && giroDados.ativos) ? giroDados.ativos[sym] : null;
            const giroBrick = Number((giroAt && giroAt.hedge && giroAt.hedge.brick) || (giroAt && giroAt.bloco));
            if (isFinite(giroBrick) && giroBrick > 0) return giroBrick;
            if (renkoBlocosSugeridos[sym] && renkoBlocosSugeridos[sym] > 0) return renkoBlocosSugeridos[sym];
            if (renkoBlocosRobo[sym] && renkoBlocosRobo[sym] > 0) return renkoBlocosRobo[sym];
            if (BRICK_SIZE_POR_ATIVO[sym]) return BRICK_SIZE_POR_ATIVO[sym];
            return brickSizeDoAtivo(sym);
        }
        // Os bricks sugeridos pela otimizacao sao o padrao da visualizacao Renko.
        function aplicarBlocosSugeridosRenko(itens) {
            let mudou = false;
            (Array.isArray(itens) ? itens : []).forEach((it) => {
                const sym = String((it && it.ativo) || "").toUpperCase();
                const sug = Number(it && it.brick_sugerido);
                if (!sym) return;
                if (isFinite(sug) && sug > 0) {
                    if (Math.abs(Number(renkoBlocosSugeridos[sym] || 0) - sug) > 1e-12) mudou = true;
                    renkoBlocosSugeridos[sym] = sug;
                } else if (renkoBlocosSugeridos[sym] !== undefined) {
                    delete renkoBlocosSugeridos[sym];
                    mudou = true;
                }
            });
            if (!mudou) return;
            try { localStorage.setItem(RENKO_SUGERIDOS_STORAGE_KEY, JSON.stringify(renkoBlocosSugeridos)); } catch (e) {}
            Object.keys(estadoRenko).forEach((k) => delete estadoRenko[k]);
            if (typeof multiPaineis !== "undefined") {
                multiPaineis.forEach((p) => { p.chave = null; p.estadoRenko = null; p.renkoAssinatura = ""; });
            }
            atualizarControleRenkoGrafico();
            atualizarMarcaDagua();
            if (tipoGraficoSelecionado === "renko") {
                try { desenharGraficoPrincipal(true); } catch (e) {}
            }
            if (typeof desenharTodosExtras === "function") {
                try { desenharTodosExtras(true); } catch (e) {}
            }
        }
        async function carregarSugestoesRenkoVisual() {
            try {
                const resp = await fetch(`${API_URL}/api/otimizacao/renko`, { cache: "no-store" });
                if (!resp.ok) return;
                const dados = await resp.json();
                if (dados && Array.isArray(dados.ativos)) aplicarBlocosSugeridosRenko(dados.ativos);
            } catch (e) {}
        }
        function passoBlocoRenko(ativo, valorBase) {
            const sym = String(ativo || "").toUpperCase();
            if (/^(WIN|IND)/.test(sym)) return 5;
            if (/^(WDO|DOL)/.test(sym)) return 0.5;
            const atual = (isFinite(valorBase) && valorBase > 0) ? valorBase : brickSizeDoAtivo(sym);
            const pf = precisaoDoAtivo(sym);
            if (atual >= 10) return 1;
            if (atual >= 1) return 0.5;
            if (atual >= 0.1) return 0.01;
            if (atual >= 0.01) return 0.005;
            if (atual >= 0.001) return 0.0005;
            return Math.max(pf.minMove, 0.00005);
        }
        function atualizarControleRenkoGrafico() {
            const sym = String(ativoSelecionado || "").toUpperCase();
            const elAtivo = document.getElementById("sel-painel-alvo");
            const input = document.getElementById("chart-renko-input");
            const elPts = document.getElementById("chart-renko-pts");
            if (!sym) return;
            const brick = brickSizeDoAtivo(sym);
            const pf = precisaoDoAtivo(sym);
            if (elAtivo) { elAtivo.innerText = sym; elAtivo.title = sym === String(ativoSelecionado || "").toUpperCase() ? `Gráfico principal: ${sym}` : `Gráfico extra: ${sym}`; }
            if (input && document.activeElement !== input) {
                input.step = String(passoBlocoRenko(sym, brick));
                input.value = String(Number(brick.toFixed(Math.max(pf.precision, 2))));
            }
            if (elPts) {
                const pt = Number((estado[sym] || {}).point);
                elPts.innerText = "pts";
            }
        }
        function atualizarCampoRenkoCard(ativo) {
            const sym = String(ativo || "").toUpperCase();
            const brickRobo = brickSizeRoboDoAtivo(sym);
            const pf = precisaoDoAtivo(sym);
            const valFmt = String(Number(brickRobo.toFixed(Math.max(pf.precision, 2))));
            const card = document.getElementById(`card-${sym}`);
            if (card) {
                const elVal = card.querySelector('[data-campo="renko-brick-robo"]');
                if (elVal) elVal.innerText = valFmt;
                const elPts = card.querySelector('[data-campo="renko-pts"]');
                if (elPts) {
                    const pt = Number((estado[sym] || {}).point);
                    if (/^(WIN|IND|WDO|DOL)/.test(sym)) {
                        elPts.innerText = `${formatarNumero(brickRobo, /^(WDO|DOL)/.test(sym) ? 1 : 0)} pts`;
                    } else if (isFinite(pt) && pt > 0) {
                        elPts.innerText = `${formatarNumero(Math.round(brickRobo / pt))} pts`;
                    } else {
                        elPts.innerText = `robô`;
                    }
                }
            }
            const linhaParam = document.querySelector(`#cfg-parametros-ativos [data-parametro-ativo="${sym}"]`);
            if (linhaParam) {
                const inputParam = linhaParam.querySelector('[data-campo="brick_size"]');
                if (inputParam && document.activeElement !== inputParam) {
                    inputParam.step = String(passoBlocoRenko(sym, brickRobo));
                    inputParam.value = valFmt;
                }
            }
            if (sym === String(ativoSelecionado || "").toUpperCase()) {
                atualizarControleRenkoGrafico();
            }
        }
        // Controles 100% VISUAIS do grafico (NUNCA enviam POST para o robo)
        function ajustarBlocoVisual(ativo, direcao) {
            const sym = String(ativo || "").toUpperCase();
            const atual = brickSizeDoAtivo(sym);
            const passo = passoBlocoRenko(sym, atual);
            const pf = precisaoDoAtivo(sym);
            const casas = Math.max(pf.precision, 2);
            const novo = Number(Math.max(pf.minMove, atual + direcao * passo).toFixed(casas));
            definirBlocoVisual(sym, novo);
        }
        function definirBlocoVisual(ativo, valorBruto) {
            const sym = String(ativo || "").toUpperCase();
            const valor = Number(String(valorBruto).replace(",", "."));
            if (!isFinite(valor) || valor <= 0) {
                atualizarControleRenkoGrafico();
                return;
            }
            renkoBlocosVisual[sym] = valor;
            delete estadoRenko[sym];
            try { localStorage.setItem(RENKO_VISUAL_STORAGE_KEY, JSON.stringify(renkoBlocosVisual)); } catch (e) {}
            if (sym === String(ativoSelecionado || "").toUpperCase()) {
                atualizarControleRenkoGrafico();
                atualizarMarcaDagua();
                if (tipoGraficoSelecionado === "renko") {
                    desenharGraficoPrincipal(true);
                }
            }
            if (typeof multiPaineis !== "undefined") {
                multiPaineis.forEach((p, i) => {
                    if (String(multiAtivos[i] || "").toUpperCase() === sym) {
                        p.estadoRenko = null;
                        try { desenharExtra(i, true); } catch (e) {}
                    }
                });
            }
        }
        function sincronizarVisualComRobo(ativo) {
            const sym = String(ativo || "").toUpperCase();
            const brickRobo = brickSizeRoboDoAtivo(sym);
            if (isFinite(brickRobo) && brickRobo > 0) {
                definirBlocoVisual(sym, brickRobo);
                adicionarLog("GRÁFICO", `${sym}: visualização alinhada ao bloco do robô (${brickRobo})`);
            }
        }
        // Controle OPERACIONAL do robo (chamado apenas da aba Configuracao dos Ativos / Gestao de Risco)
        async function definirBlocoRobo(ativo, valorBruto) {
            const sym = String(ativo || "").toUpperCase();
            const valor = Number(String(valorBruto).replace(",", "."));
            if (!isFinite(valor) || valor <= 0) {
                atualizarCampoRenkoCard(sym);
                return false;
            }
            renkoBlocosRobo[sym] = valor;
            atualizarCampoRenkoCard(sym);
            const pt = Number((estado[sym] || {}).point);
            const ptsTxt = (isFinite(pt) && pt > 0) ? ` (${Math.round(valor / pt)} pts)` : "";
            adicionarLog("ROBÔ", `${sym}: bloco operacional salvo em ${valor}${ptsTxt} (gráfico visual preservado)`);
            try {
                const resp = await fetch(`${API_URL}/api/configuracao/renko`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ ativo: sym, brick_size: valor }),
                });
                return resp.ok;
            } catch (e) {
                return false;
            }
        }
        // Lightweight Charts renderiza timestamps como UTC; converte UTC real
        // para o horario local do navegador (ex.: Brasilia -03:00).
        const FUSO_LOCAL_OFFSET_S = new Date().getTimezoneOffset() * 60;
        function normalizarTempoUtc(tRaw, ehBarraAtual = false) {
            let t = Math.floor(Number(tRaw));
            if (!isFinite(t) || t <= 0) return 0;
            const agora = Math.floor(Date.now() / 1000);
            if (t > agora + 120) {
                t -= Math.round((t - agora) / 900) * 900;
            } else if (ehBarraAtual && (agora - t) > 600 && (agora - t) <= 14 * 3600) {
                // Corrige barras ao vivo de servidores em fuso negativo (ex.: XP B3 UTC-3).
                t += Math.round((agora - t) / 900) * 900;
            }
            return t;
        }
        function paraTempoGrafico(tUtc) {
            return tUtc - FUSO_LOCAL_OFFSET_S;
        }

        const TIMEFRAMES = ["1m","5m","15m","1h","4h","1D","1S","1M","3M","6M","YTD","1A","2A","5A","10A","TUDO"];

        const casasDecimais = (preco, ativo) => {
            if (ativo) return precisaoDoAtivo(ativo).precision;
            if (typeof preco === "number" && isFinite(preco) && preco > 0) {
                if (preco < 20) return 5;
                if (preco < 500) return 3;
            }
            return 2;
        };
        function formatarPreco(preco, ativo) {
            if (typeof preco !== "number" || !isFinite(preco)) return "--";
            const casas = casasDecimais(preco, ativo);
            return preco.toLocaleString("pt-BR", { minimumFractionDigits: casas, maximumFractionDigits: casas });
        }
        function formatarNumero(valor, casas = 0) {
            if (typeof valor !== "number" || !isFinite(valor)) return "--";
            return valor.toLocaleString("pt-BR", { minimumFractionDigits: casas, maximumFractionDigits: casas });
        }
        function ehAtivoB3(ativo) {
            return /^(WIN|IND|WDO|DOL|BIT)/.test(String(ativo || "").toUpperCase());
        }
        function valorPontoB3(ativo) {
            const sym = String(ativo || "").toUpperCase();
            if (/^(WDO|DOL)/.test(sym)) return 10.0;
            if (/^(WIN|IND)/.test(sym)) return 0.2;
            return 1.0;
        }
        let moedaBackend = null;
        function ehPerfilB3() {
            if (location.port === "8001" || location.pathname.startsWith("/b3")) return true;
            if (location.port === "8000" || location.pathname.startsWith("/forex")) return false;
            if (moedaBackend) return moedaBackend === "BRL";
            if (mt5Dados && mt5Dados.moeda) return String(mt5Dados.moeda).toUpperCase() === "BRL";
            return ativosConhecidos.length > 0 && ativosConhecidos.every((a) => ehAtivoB3(a));
        }
        function moedaPerfil() {
            return ehPerfilB3() ? "BRL" : "USD";
        }
        function moedaDoAtivo(ativo) {
            const sym = String(ativo || "").trim().toUpperCase();
            if (sym) return ehAtivoB3(sym) ? "BRL" : "USD";
            return moedaPerfil();
        }
        function simboloMoeda(moeda = null) {
            return String(moeda || moedaPerfil()).toUpperCase() === "BRL" ? "R$" : "US$";
        }
        function formatarBrl(valor, casas = 2) {
            const v = Number(valor);
            if (!isFinite(v)) return "--";
            const sinal = v > 0 ? "+" : v < 0 ? "-" : "";
            return `${sinal}R$ ${formatarNumero(Math.abs(v), casas)}`;
        }
        function formatarUsd(valor, casas = 2) {
            const v = Number(valor);
            if (!isFinite(v)) return "--";
            const sinal = v > 0 ? "+" : v < 0 ? "-" : "";
            return `${sinal}US$ ${formatarNumero(Math.abs(v), casas)}`;
        }
        function formatarMoeda(valor, casas = 2, moeda = null) {
            const m = String(moeda || moedaPerfil()).toUpperCase();
            return m === "BRL" ? formatarBrl(valor, casas) : formatarUsd(valor, casas);
        }
        function atualizarRotulosMoeda() {
            const ehB3 = ehPerfilB3();
            const cod = ehB3 ? "BRL" : "USD";
            const simb = ehB3 ? "R$" : "US$";
            const setTxt = (id, txt) => { const e = document.getElementById(id); if (e) e.innerText = txt; };
            setTxt("lbl-stop-financeiro", `Stop Financeiro — Gain (${cod} · 0 = desligado)`);
            const inpStop = document.getElementById("cfg-stop-financeiro");
            if (inpStop) inpStop.title = `Fecha a operação quando o ganho em ${cod} atingir este valor. 0 = desligado.`;
            setTxt("lbl-exec-pnl", `PnL (${simb})`);
            setTxt("th-ops-pnl", `PnL (${simb})`);
            setTxt("lbl-efi-pnl", `Realizado (${simb})`);
            setTxt("th-efi-pnl", `Realizado (${simb})`);
            setTxt("th-efi-pnl-med", `Flutuante (${simb})`);
            setTxt("lbl-cam6-moeda", cod);
        }
        function horaDe(iso) {
            if (!iso) return "--:--:--";
            const data = new Date(iso);
            return isNaN(data) ? "--:--:--" : data.toLocaleTimeString("pt-BR");
        }
        function adicionarLog(origem, mensagem) {
            const console_ = document.getElementById("console-logs");
            if (console_.children.length === 1 && console_.children[0].classList.contains("text-[#9aa0a6]")) console_.innerHTML = "";
            const linha = document.createElement("div");
            linha.innerHTML = `<span class="text-[#9aa0a6]">${horaDe(new Date().toISOString())}</span> <span class="text-[#00c805]">[${origem}]</span> <span>${mensagem}</span>`;
            console_.appendChild(linha);
            while (console_.children.length > LIMITE_LOGS) console_.removeChild(console_.firstChild);
            console_.scrollTop = console_.scrollHeight;
        }
        function limparLogs() { document.getElementById("console-logs").innerHTML = ""; }

        const MACD_HIST_STORAGE_PREFIX = "b3_macd_hist_v2_";
        const macdSaveTimers = {};
        function carregarMacdSalvo(ativo, serie) {
            if (!serie || !serie.macd || serie.macd.length) return;
            try {
                const raw = localStorage.getItem(MACD_HIST_STORAGE_PREFIX + String(ativo).toUpperCase());
                if (!raw) return;
                const dados = JSON.parse(raw);
                if (!dados || !Array.isArray(dados.t) || !Array.isArray(dados.h)) return;
                const n = Math.min(dados.t.length, dados.h.length, Array.isArray(dados.l) ? dados.l.length : dados.t.length, Array.isArray(dados.s) ? dados.s.length : dados.t.length);
                const ini = Math.max(0, n - HIST_MAX);
                for (let i = ini; i < n; i++) {
                    serie.macdTempos.push(Number(dados.t[i]) || 0);
                    serie.macd.push(Number(dados.h[i]) || 0);
                    serie.macdLinha.push(Number(dados.l && dados.l[i]) || 0);
                    serie.macdSinal.push(Number(dados.s && dados.s[i]) || 0);
                }
            } catch (e) {}
        }
        function agendarSalvarMacd(ativo, serie) {
            if (!serie) return;
            const chave = String(ativo).toUpperCase();
            if (macdSaveTimers[chave]) return;
            macdSaveTimers[chave] = setTimeout(() => {
                delete macdSaveTimers[chave];
                try {
                    localStorage.setItem(MACD_HIST_STORAGE_PREFIX + chave, JSON.stringify({
                        t: serie.macdTempos.slice(-HIST_MAX),
                        h: serie.macd.slice(-HIST_MAX),
                        l: serie.macdLinha.slice(-HIST_MAX),
                        s: serie.macdSinal.slice(-HIST_MAX),
                    }));
                } catch (e) {}
            }, 3000);
        }

        function registrarAmostra(ativo, dados, deSnapshot = false) {
            const agora = Date.now();
            const carimbo = Date.parse(dados.recebido_em || "");
            const tempoAmostra = deSnapshot && !isNaN(carimbo) ? carimbo : agora;
            recebidoEm[ativo] = tempoAmostra;
            const tsEa = Date.parse(dados.ts || "");
            ultimoTsEa[ativo] = isNaN(tsEa) ? agora : tsEa;
            const serie = historico[ativo] || (historico[ativo] = { precos: [], deltas: [], tempos: [], velas1m: [], macd: [], macdTempos: [], macdLinha: [], macdSinal: [], macdTick: [], macdTickTempos: [], macdTickLinha: [], macdTickSinal: [], macdTickPronto: [] });
            if (!serie.tempos) serie.tempos = [];
            if (!serie.velas1m) serie.velas1m = [];
            if (!serie.macd) serie.macd = [];
            if (!serie.macdTempos) serie.macdTempos = [];
            if (!serie.macdLinha) serie.macdLinha = [];
            if (!serie.macdSinal) serie.macdSinal = [];
            const preco = Number(dados.last);
            if (isFinite(preco) && preco > 0) {
                serie.precos.push(preco);
                // Tempo real UTC de chegada (sem empurrar o relogio para o futuro).
                const tNow = Math.floor(agora / 1000);
                serie.tempos.push(tNow);
                if (serie.precos.length > HIST_MAX) serie.precos.shift();
                if (serie.tempos.length > HIST_MAX) serie.tempos.shift();

                // Velas de 1 minuto reais do MT5 (normalizadas para UTC real).
                let alterouOrdem = false;
                const adicionarVela = (barra, ehBarraAtual = false) => {
                    if (!barra || typeof barra.t !== "number" || !isFinite(barra.t)) return;
                    const tUtc = normalizarTempoUtc(barra.t, ehBarraAtual);
                    if (!tUtc) return;
                    const vela = { time: tUtc, open: Number(barra.o), high: Number(barra.h), low: Number(barra.l), close: Number(barra.c) };
                    if (!isFinite(vela.open) || !isFinite(vela.close) || !isFinite(vela.high) || !isFinite(vela.low)) return;
                    const n = serie.velas1m.length;
                    if (n > 0 && serie.velas1m[n - 1].time === vela.time) {
                        serie.velas1m[n - 1] = vela;
                    } else if (n === 0 || vela.time > serie.velas1m[n - 1].time) {
                        serie.velas1m.push(vela);
                    } else {
                        const idx = serie.velas1m.findIndex((v) => v.time === vela.time);
                        if (idx >= 0) serie.velas1m[idx] = vela;
                        else { serie.velas1m.push(vela); alterouOrdem = true; }
                    }
                };
                if (Array.isArray(dados.velas1m)) dados.velas1m.forEach((b) => adicionarVela(b, false));
                adicionarVela(dados.bar1m_prev, true);
                adicionarVela(dados.bar1m, true);
                if (alterouOrdem) serie.velas1m.sort((a, b) => a.time - b.time);
                if (serie.velas1m.length > VELAS_MAX) serie.velas1m.splice(0, serie.velas1m.length - VELAS_MAX);
            }
            serie.deltas.push(Number(dados.delta) || 0);
            if (serie.deltas.length > HIST_MAX) serie.deltas.shift();
            carregarMacdSalvo(ativo, serie);
            serie.macd.push(Number(dados.direcao_macd) || 0);
            serie.macdTempos.push(Math.floor(tempoAmostra / 1000));
            serie.macdLinha.push(Number(dados.macd) || 0);
            serie.macdSinal.push(Number(dados.macd_sinal) || 0);
            if (serie.macd.length > HIST_MAX) { serie.macd.shift(); serie.macdTempos.shift(); serie.macdLinha.shift(); serie.macdSinal.shift(); }
            agendarSalvarMacd(ativo, serie);
            if (deSnapshot) return;
            const marcas = chegadas[ativo] || (chegadas[ativo] = []);
            marcas.push(agora);
            while (marcas.length && agora - marcas[0] > JANELA_TAXA_MS) marcas.shift();
        }
        function taxaDeTicks(ativo) {
            const marcas = chegadas[ativo] || [];
            if (marcas.length < 2) return 0;
            const janela = Math.max(1000, Date.now() - marcas[0]);
            return marcas.length / (janela / 1000);
        }

        function desenharSparkline(canvas, serie) {
            if (!canvas || !serie || serie.length < 2) return;
            const dpr = window.devicePixelRatio || 1;
            const largura = canvas.clientWidth || 120;
            const altura = canvas.clientHeight || 24;
            if (canvas.width !== Math.round(largura * dpr) || canvas.height !== Math.round(altura * dpr)) {
                canvas.width = Math.round(largura * dpr);
                canvas.height = Math.round(altura * dpr);
            }
            const ctx = canvas.getContext("2d");
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            ctx.clearRect(0, 0, largura, altura);
            const min = Math.min(...serie);
            const max = Math.max(...serie);
            const faixa = (max - min) || Math.abs(max) * 1e-4 || 1;
            const passo = largura / Math.max(1, serie.length - 1);
            const y = (p) => altura - 2 - ((p - min) / faixa) * (altura - 4);
            const subiu = serie[serie.length - 1] >= serie[0];
            ctx.beginPath();
            serie.forEach((p, i) => i ? ctx.lineTo(i * passo, y(p)) : ctx.moveTo(0, y(p)));
            ctx.strokeStyle = subiu ? "#00c805" : "#ff3b30";
            ctx.lineWidth = 1.5;
            ctx.stroke();
        }

        function desenharMacd(canvas, serie) {
            if (!canvas) return;
            const dpr = window.devicePixelRatio || 1;
            const largura = canvas.clientWidth || 300;
            const altura = canvas.clientHeight || 160;
            if (canvas.width !== Math.round(largura * dpr) || canvas.height !== Math.round(altura * dpr)) {
                canvas.width = Math.round(largura * dpr);
                canvas.height = Math.round(altura * dpr);
            }
            const ctx = canvas.getContext("2d");
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            ctx.clearRect(0, 0, largura, altura);
            const dados = (serie && serie.length) ? serie : [];
            if (!dados.length) {
                ctx.fillStyle = "#9aa0a6";
                ctx.font = "12px monospace";
                ctx.fillText("Aguardando dados...", 10, altura / 2);
                return;
            }

            const padDir = 54;
            const padEsq = 6;
            const padV = 12;
            const areaW = Math.max(40, largura - padEsq - padDir);
            const areaH = Math.max(40, altura - padV * 2);

            const maxAbs = Math.max(0.55, ...dados.map((v) => Math.abs(v)));
            const nDados = dados.length;
            const passo = nDados > 1 ? areaW / Math.max(1, nDados - 1) : 0;
            const yZero = padV + areaH / 2;
            const escala = (areaH / 2) / maxAbs;

            // Grade horizontal sutil e rotulos do eixo Y (direita)
            ctx.font = "10px monospace";
            ctx.textAlign = "right";
            ctx.textBaseline = "middle";
            const niveis = [maxAbs, maxAbs / 2, 0, -maxAbs / 2, -maxAbs];
            niveis.forEach((nv) => {
                const y = yZero - nv * escala;
                ctx.strokeStyle = nv === 0 ? "#52525b" : "rgba(255,255,255,0.06)";
                ctx.lineWidth = nv === 0 ? 1.2 : 1;
                ctx.beginPath();
                ctx.moveTo(padEsq, y);
                ctx.lineTo(padEsq + areaW, y);
                ctx.stroke();
                ctx.fillStyle = nv === 0 ? "#e4e4e7" : "#71717a";
                const txt = (nv > 0 ? "+" : "") + nv.toFixed(maxAbs >= 2 ? 1 : 2);
                ctx.fillText(txt, largura - 4, y);
            });

            // Zona de filtro minimo MACD (+/- 0.50 bps)
            const limiar = 0.50;
            if (limiar < maxAbs * 0.92) {
                ctx.save();
                ctx.setLineDash([4, 4]);
                ctx.strokeStyle = "rgba(250, 204, 21, 0.45)";
                ctx.lineWidth = 1;
                [limiar, -limiar].forEach((lv) => {
                    const yL = yZero - lv * escala;
                    ctx.beginPath();
                    ctx.moveTo(padEsq, yL);
                    ctx.lineTo(padEsq + areaW, yL);
                    ctx.stroke();
                });
                ctx.restore();
            }

            // Histograma estilo TradingView (4 cores de momentum: crescendo vs enfraquecendo)
            const largBarra = Math.max(1.5, Math.min(8, passo * 0.68));
            dados.forEach((v, i) => {
                const ant = i > 0 ? dados[i - 1] : v;
                const subindo = v >= ant;
                const x = nDados > 1 ? padEsq + i * passo : padEsq + areaW / 2;
                const h = v * escala;
                if (v >= 0) {
                    ctx.fillStyle = subindo ? "#00e676" : "rgba(0, 200, 5, 0.45)";
                    ctx.fillRect(x - largBarra / 2, yZero - h, largBarra, Math.max(1, h));
                } else {
                    ctx.fillStyle = !subindo ? "#ff3b30" : "rgba(255, 138, 101, 0.65)";
                    ctx.fillRect(x - largBarra / 2, yZero, largBarra, Math.max(1, -h));
                }
            });

            // Linha de contorno sobre o histograma para destacar inclinacao e viradas
            if (nDados > 1) {
                ctx.strokeStyle = "#facc15";
                ctx.lineWidth = 1.5;
                ctx.beginPath();
                dados.forEach((v, i) => {
                    const x = padEsq + i * passo;
                    const y = yZero - v * escala;
                    if (i === 0) ctx.moveTo(x, y);
                    else ctx.lineTo(x, y);
                });
                ctx.stroke();
            }

            const ultimo = dados[dados.length - 1];
            const penultimo = dados.length > 1 ? dados[dados.length - 2] : ultimo;
            const tendencia = ultimo > penultimo ? "↗" : (ultimo < penultimo ? "↘" : "→");
            const el = document.getElementById("macd-valor");
            if (el) {
                const dirTxt = ultimo >= 0
                    ? (ultimo >= penultimo ? "Compra ↑" : "Compra enfraquecendo")
                    : (ultimo <= penultimo ? "Venda ↓" : "Venda enfraquecendo");
                el.innerText = `${ultimo >= 0 ? "+" : ""}${ultimo.toFixed(4)} ${tendencia} (${dirTxt})`;
                el.className = `text-sm font-mono font-bold ${ultimo >= 0 ? "text-[#00c805]" : "text-[#ff3b30]"}`;
            }
        }

        // Barras exibidas no grafico principal (mesmos tempos do eixo X do preco).
        function barrasDoGraficoAtual(histAtivo) {
            const tipo = tipoGraficoSelecionado;
            if (tipo === "renko") {
                const st = estadoRenko[ativoSelecionado];
                if (st) {
                    const tempos = st.fechados.map((b) => b.time);
                    tempos.push(st.tempoAberto);
                    return tempos;
                }
            }
            const velas1m = histAtivo.velas1m || [];
            if (velas1m.length >= 2) {
                const segundos = TF_SEGUNDOS[timeframeSelecionado] || 60;
                return agregarVelas(velas1m, segundos).map((v) => v.time);
            }
            const temposRaw = histAtivo.tempos || [];
            if (temposRaw.length) {
                let ultT = 0;
                return temposRaw.map((t) => {
                    let td = paraTempoGrafico(t);
                    if (td <= ultT) td = ultT + 1;
                    ultT = td;
                    return td;
                });
            }
            return [];
        }

        function fechamentosDasBarras(histAtivo, barTimes) {
            const tipo = tipoGraficoSelecionado;
            if (tipo === "renko") {
                const st = estadoRenko[ativoSelecionado];
                if (st) {
                    const closes = st.fechados.map((b) => Number(b.close) || 0);
                    const d = estado[ativoSelecionado] || {};
                    const ultimo = Number(d.last) || Number((histAtivo.velas1m || []).slice(-1)[0]?.close) || 0;
                    closes.push(ultimo);
                    return closes;
                }
            }
            const velas1m = histAtivo.velas1m || [];
            if (velas1m.length >= 2) {
                const segundos = TF_SEGUNDOS[timeframeSelecionado] || 60;
                return agregarVelas(velas1m, segundos).map((v) => Number(v.close) || 0);
            }
            return (histAtivo.precos || []).slice(-barTimes.length);
        }

        // MACD classico (12/26/9) apenas do preco, em bps; sem fluxo de agressao.
        function macdLinhaEHistograma(closes) {
            const alphaC = 2.0 / 13.0;
            const alphaL = 2.0 / 27.0;
            const alphaS = 2.0 / 10.0;
            let pc = 0, pl = 0, sc = 0;
            const linha = [], hist = [];
            for (let i = 0; i < closes.length; i++) {
                const p = Number(closes[i]) || 0;
                if (!(p > 0)) { linha.push(0); hist.push(0); continue; }
                if (i === 0 || pc === 0 || pl === 0) {
                    pc = p;
                    pl = p;
                    sc = 0;
                } else {
                    pc = p * alphaC + pc * (1 - alphaC);
                    pl = p * alphaL + pl * (1 - alphaL);
                }
                const macdBps = (pc - pl) / p * 10000;
                sc = macdBps * alphaS + sc * (1 - alphaS);
                linha.push(macdBps);
                hist.push(macdBps - sc);
            }
            return { linha, hist };
        }

        // Histograma MACD calculado nas mesmas barras do grafico de preco (blocos Renko ou velas).
        function seriesMacdAlinhadas(histAtivo, barTimes) {
            const valoresBarra = new Array(barTimes.length).fill(null);
            const closes = fechamentosDasBarras(histAtivo, barTimes);
            const hist = macdLinhaEHistograma(closes).hist;
            for (let i = 0; i < barTimes.length && i < hist.length; i++) {
                valoresBarra[i] = hist[i];
            }
            return valoresBarra;
        }

        // MACD dedicado: histograma alinhado ao eixo X do grafico de preco.
        function desenharMacdGrafico(canvas) {
            if (!canvas) return;
            const chart = graficoPrincipal;
            const yfChart = document.getElementById("yf-chart");
            const dpr = window.devicePixelRatio || 1;
            const largura = canvas.clientWidth || 300;
            const altura = canvas.clientHeight || 120;
            if (canvas.width !== Math.round(largura * dpr) || canvas.height !== Math.round(altura * dpr)) {
                canvas.width = Math.round(largura * dpr);
                canvas.height = Math.round(altura * dpr);
            }
            const ctx = canvas.getContext("2d");
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            ctx.clearRect(0, 0, largura, altura);
            const esperando = () => {
                ctx.fillStyle = "#9aa0a6";
                ctx.font = "12px monospace";
                ctx.fillText("Aguardando dados...", 10, altura / 2);
            };
            if (!chart || !yfChart) { esperando(); return; }
            const histAtivo = historico[ativoSelecionado] || {};
            const barTimes = barrasDoGraficoAtual(histAtivo);
            if (!barTimes.length) { esperando(); return; }
            const valores = seriesMacdAlinhadas(histAtivo, barTimes);
            const ts = chart.timeScale();
            const range = ts.getVisibleLogicalRange();
            const i0 = range ? Math.max(0, Math.floor(range.from) - 1) : 0;
            const i1 = range ? Math.min(barTimes.length - 1, Math.ceil(range.to) + 1) : barTimes.length - 1;
            const xs = [];
            for (let i = i0; i <= i1; i++) {
                let x = null;
                try { x = ts.timeToCoordinate(barTimes[i]); } catch (e) {}
                xs[i] = x;
            }
            const visiveis = [];
            for (let i = i0; i <= i1; i++) {
                const v = valores[i];
                if (v === null || v === undefined || !isFinite(v)) continue;
                if (xs[i] === null || xs[i] === undefined) continue;
                visiveis.push({ i, v: Number(v) });
            }
            if (!visiveis.length) { esperando(); return; }
            const maxAbs = Math.max(0.001, ...visiveis.map((b) => Math.abs(b.v)));
            const rectChart = yfChart.getBoundingClientRect();
            const rectCanvas = canvas.getBoundingClientRect();
            const offX = rectChart.left - rectCanvas.left;
            let paneW = rectChart.width;
            try { paneW = ts.width() || paneW; } catch (e) {}
            const yZero = altura / 2;
            const alturaUtil = altura / 2 - 6;
            const escala = alturaUtil / maxAbs;
            const limitarH = (h) => Math.max(-alturaUtil, Math.min(alturaUtil, h));
            // linha zero na largura do painel de preco
            ctx.strokeStyle = "#3a3a3a";
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(offX, yZero);
            ctx.lineTo(offX + paneW, yZero);
            ctx.stroke();
            ctx.save();
            ctx.beginPath();
            ctx.rect(offX, 0, paneW, altura);
            ctx.clip();
            const primeiro = visiveis[0];
            const ultimoVis = visiveis[visiveis.length - 1];
            const passoPx = (visiveis.length > 1 && ultimoVis.i > primeiro.i)
                ? Math.abs(xs[ultimoVis.i] - xs[primeiro.i]) / (ultimoVis.i - primeiro.i)
                : 4;
            if (passoPx < 1.2) {
                const colunas = new Map();
                visiveis.forEach((b) => {
                    colunas.set(Math.round(offX + xs[b.i]), b);
                });
                colunas.forEach((b, x) => {
                    const h = limitarH(b.v * escala);
                    ctx.fillStyle = b.v >= 0 ? "#00c805" : "#ff3b30";
                    if (b.v >= 0) ctx.fillRect(x, yZero - h, 1, h);
                    else ctx.fillRect(x, yZero, 1, -h);
                });
            } else {
                const barW = Math.max(1, Math.min(8, passoPx * 0.7));
                visiveis.forEach((b) => {
                    const x = offX + xs[b.i];
                    const h = limitarH(b.v * escala);
                    ctx.fillStyle = b.v >= 0 ? "#00c805" : "#ff3b30";
                    if (b.v >= 0) ctx.fillRect(x - barW / 2, yZero - h, barW, h);
                    else ctx.fillRect(x - barW / 2, yZero, barW, -h);
                });
            }
            ctx.restore();
            // Espelha estudos (especialmente linhas verticais) no indicador MACD com o mesmo eixo X.
            if (window.EstudosChart && typeof window.EstudosChart.desenharSobreposicaoMacd === "function") {
                try {
                    window.EstudosChart.desenharSobreposicaoMacd(ctx, { canvas, yfChart, paneW, altura });
                } catch (e) {}
            }
        }
        window.redesenharMacdComEstudos = function () {
            const painel = document.getElementById("macd-painel");
            if (!painel || painel.classList.contains("hidden")) return;
            const canvas = document.getElementById("macd-grafico-canvas");
            if (canvas && canvas.clientWidth > 0 && canvas.clientHeight > 0) desenharMacdGrafico(canvas);
        };


        function atualizarFrescor() {            const agora = Date.now();
            ORDEM_ATIVOS.forEach((ativo) => {
                const card = document.getElementById(`card-${ativo}`);
                if (!card) return;
                const campo = (nome) => card.querySelector(`[data-campo="${nome}"]`);
                const recebido = recebidoEm[ativo];
                const elFrescor = campo("frescor");
                const semSinal = recebido ? (agora - recebido) > LIMITE_SEM_SINAL_MS : false;
                card.classList.toggle("opacity-50", semSinal);
                if (elFrescor && recebido) {
                    const idadeS = (agora - recebido) / 1000;
                    elFrescor.innerText = semSinal ? `SEM SINAL há ${idadeS.toFixed(0)} s` : `há ${idadeS.toFixed(1)} s`;
                    elFrescor.className = semSinal ? "text-[11px] font-mono text-[#ff3b30] font-bold" : "text-[11px] font-mono text-[#9aa0a6]";
                }
                const elTaxa = campo("taxa");
                if (elTaxa) elTaxa.innerText = `${taxaDeTicks(ativo).toFixed(1).replace(".", ",")} ticks/s`;
                const elLatencia = campo("latencia");
                if (elLatencia && ultimoTsEa[ativo]) {
                    const atraso = Math.max(0, agora - ultimoTsEa[ativo]);
                    elLatencia.innerText = `latência ${atraso} ms`;
                }
            });
        }

        function conectarWebSocket() {
            socket = new WebSocket(WS_URL);
            socket.onopen = () => {
                document.getElementById("ws-indicator") && (document.getElementById("ws-indicator").className = "w-3 h-3 rounded-full bg-[#00c805]");
                const wsStatus = document.getElementById("ws-status");
                if (wsStatus) wsStatus.innerText = "Conectado (Ao Vivo)";
                adicionarLog("SISTEMA", "WebSocket conectado ao FastAPI.");
                carregarStatusInicial();
            };
            socket.onmessage = (event) => {
                let dados;
                try { dados = JSON.parse(event.data); } catch (e) { adicionarLog("RAW", event.data); return; }
                if (dados.tipo === "snapshot") { aplicarSnapshot(dados); return; }
                if (dados.tipo === "ia") { renderizarIA(dados.ia || {}, true); return; }
                if (dados.tipo === "executor") { renderizarExecutor(dados.executor); return; }
                if (dados.tipo === "mt5") { mt5Dados = dados.mt5_posicoes || null; renderizarMt5Posicoes(mt5Dados); renderizarPosicoesSimuladas(posicoesSimuladas); atualizarPnlTopo(); atualizarPnlPorOrigem(); atualizarLinhasOrdensGrafico(); if (typeof atualizarBoletaProfit === "function") atualizarBoletaProfit(); return; }
                if (dados.tipo === "giro") { renderizarGiro(dados.giro); atualizarPnlTopo(); atualizarLinhasOrdensGrafico(); return; }
                atualizarInterface(dados);
            };
            socket.onclose = () => {
                const wsStatus = document.getElementById("ws-status");
                if (wsStatus) wsStatus.innerText = "Reconectando...";
                setTimeout(conectarWebSocket, 3000);
            };
        }

        function aplicarSnapshot(snapshot) {
            const telemetria = snapshot.telemetria || {};
            if (snapshot.ia) renderizarIA(snapshot.ia, true);
            renderizarExecutor(snapshot.executor);
            mt5Dados = snapshot.mt5_posicoes || null;
            renderizarMt5Posicoes(mt5Dados);
            if (snapshot.giro !== undefined) renderizarGiro(snapshot.giro);
            renderizarPosicoesSimuladas(posicoesSimuladas);
            atualizarPnlTopo();
            atualizarPnlPorOrigem();
            atualizarLinhasOrdensGrafico(true);
            if (typeof atualizarBoletaProfit === "function") atualizarBoletaProfit();
            if (Object.keys(telemetria).length === 0) {
                adicionarLog("SISTEMA", "Snapshot: sem telemetria no Redis - aguardando atualizacoes em tempo real");
                return;
            }
            Object.keys(telemetria).forEach((ativo) => {
                const dados = telemetria[ativo];
                if (!dados || !dados.ativo) return;
                const ativoOk = garantirAtivo(dados.ativo || ativo);
                if (!ativoOk) return;
                estado[ativoOk] = dados;
                registrarAmostra(ativoOk, dados, true);
                renderizarCard(ativoOk, dados);
            });
            atualizarFrescor();
            renderizarSidebar();
            desenharGraficoPrincipal(true);
            atualizarMacdNoGrafico();
            if (multiGraficoAtivo) {
                if (multiAtivos.every((a) => !a)) { preencherExtrasPadrao(); salvarMultiPrefs(); }
                sincronizarMultiAposAtivos();
            }
            atualizarMetricas();
            atualizarOtimizacaoAoVivo(null);
            adicionarLog("SISTEMA", `snapshot: ${Object.keys(telemetria).join(", ") || "sem telemetria"}` + (snapshot.ia ? ` • IA ${snapshot.ia.regime || "?"}` : " • IA vazia"));
        }

        const ultimoLogAtivo = {};
        let ultimaSidebar = 0;
        function atualizarInterface(dados) {
            const ativo = garantirAtivo(dados.ativo || "DESCONHECIDO");
            if (!ativo) return;
            const agora = Date.now();
            estado[ativo] = dados;
            registrarAmostra(ativo, dados);
            renderizarCard(ativo, dados);
            atualizarOtimizacaoAoVivo(dados);
            renderizarIA(dados, false);
            // Sidebar inteira e reconstruida: no maximo 2x por segundo.
            if (agora - ultimaSidebar >= 500) { ultimaSidebar = agora; renderizarSidebar(); }
            if (ativo === ativoSelecionado) {
                agendarAtualizacaoGrafico();
                atualizarMacdNoGrafico();
                atualizarHeaderYahoo();
                atualizarMetricas();
                const canvasMacd = document.getElementById("macd-canvas");
                if (canvasMacd) desenharMacd(canvasMacd, (historico[ativo] || {}).macd || []);
                atualizarPnlTopo();
            } else {
                atualizarPnlCard(ativo);
            }
            if (multiGraficoAtivo) agendarAtualizacaoExtras(ativo);
            // Console: no maximo 1 linha por ativo a cada 400 ms, para nao travar a tela.
            if (!ultimoLogAtivo[ativo] || agora - ultimoLogAtivo[ativo] >= 400) {
                ultimoLogAtivo[ativo] = agora;
                const absorcao = dados.absorcao ? ` absorcao=${dados.absorcao.lado}` : "";
                adicionarLog(ativo, `last=${formatarPreco(dados.last)} delta=${formatarNumero(dados.delta)} imb=${formatarNumero(dados.imbalance, 2)} ticks=${dados.janela_ticks ?? dados.ticks}${absorcao} pode_operar=${dados.pode_operar}`);
            }
        }

        function renderizarIA(dados, deIa = false) {
            iaAtual = dados || null;
            if (dados.regime) {
                const regime = document.getElementById("ia-regime");
                regime.innerText = dados.regime;
                regime.className = "text-2xl font-extrabold mb-2 " + (dados.regime === "TENDENCIA_ALTA" ? "text-[#00c805]" : dados.regime === "TENDENCIA_BAIXA" ? "text-[#ff3b30]" : dados.regime === "BLOQUEADO" ? "text-red-500" : "text-amber-400");
            }
            if (typeof dados.multiplicador_mao === "number") document.getElementById("ia-multiplicador").innerText = `Mão: ${dados.multiplicador_mao.toFixed(1)}x`;
            if (dados.motivo) document.getElementById("ia-motivo").innerText = dados.motivo;
            if (deIa) {
                iaAtualizadaEm = dados.ts || new Date().toISOString();
                const el = document.getElementById("ia-atualizacao");
                const idadeMin = (Date.now() - Date.parse(iaAtualizadaEm)) / 60000;
                el.innerText = isNaN(idadeMin) ? horaDe(iaAtualizadaEm) : `${horaDe(iaAtualizadaEm)} • há ${idadeMin.toFixed(0)} min`;
                el.className = `text-xs ${idadeMin > 15 ? "text-[#ff3b30]" : "text-[#9aa0a6]"}`;
            }
        }

        function renderizarExecutor(executor) {
            const el = (id) => document.getElementById(id);
            ultimoExecutor = executor || null;
            const status = el("exec-status");
            const diaMt5 = (mt5Dados && mt5Dados.dia && typeof mt5Dados.dia === "object") ? mt5Dados.dia : null;
            if (diaMt5) {
                const moedaMt5 = String(mt5Dados.moeda || moedaPerfil()).toUpperCase();
                const fechados = Number(diaMt5.fechados) || 0;
                const wins = Number(diaMt5.wins) || 0;
                const losses = Number(diaMt5.losses) || 0;
                const abertas = Array.isArray(mt5Dados.posicoes) ? mt5Dados.posicoes.length : 0;
                const realDia = Number(diaMt5.realizado) || 0;
                const flutDia = Number(diaMt5.flutuante) || 0;
                const liqDia = Number(diaMt5.liquido) || (realDia + flutDia);
                const taxa = (wins + losses) > 0 ? (wins / (wins + losses) * 100) : 0;
                if (el("exec-entradas")) el("exec-entradas").innerText = formatarNumero(fechados);
                if (el("exec-acertos")) el("exec-acertos").innerText = formatarNumero(wins);
                if (el("exec-erros")) el("exec-erros").innerText = formatarNumero(losses);
                if (el("exec-expirados")) el("exec-expirados").innerText = formatarNumero(abertas);
                const elTaxa = el("exec-taxa");
                if (elTaxa) {
                    elTaxa.innerText = `${taxa.toFixed(1).replace(".", ",")}%`;
                    elTaxa.className = `text-2xl font-mono font-bold ${taxa >= 50 ? "text-[#00c805]" : "text-[#ff3b30]"}`;
                }
                const elPnl = el("exec-pnl");
                if (elPnl) {
                    elPnl.innerText = formatarMoeda(realDia, 2, moedaMt5);
                    elPnl.className = `text-2xl font-mono font-bold ${realDia > 0 ? "text-[#00c805]" : realDia < 0 ? "text-[#ff3b30]" : "text-white"}`;
                }
                if (status) {
                    status.innerText = abertas > 0 ? `MT5 REAL · ${abertas} ABERTA(S)` : "MT5 REAL · MONITORANDO";
                    status.className = abertas > 0 ? "text-xs font-bold px-2 py-1 rounded bg-amber-500/20 text-amber-300" : "text-xs font-bold px-2 py-1 rounded bg-[#00c805]/20 text-[#00c805]";
                }
                if (el("exec-atualizacao")) el("exec-atualizacao").innerText = horaDe(mt5Dados.atualizado_em);
                const po = diaMt5.por_origem || {};
                const txtOrig = ["MACD", "TELEMETRIA", "GIRO", "MANUAL"]
                    .filter((k) => po[k] && (po[k].fechados > 0 || Math.abs(po[k].realizado || 0) > 0))
                    .map((k) => `${k}: ${po[k].fechados} (${formatarMoeda(po[k].realizado || 0, 2, moedaMt5)})`)
                    .join(" · ");
                if (el("exec-detalhe")) {
                    el("exec-detalhe").innerText = `Conciliado MT5 (${diaMt5.data_brt || "Hoje"}): Real ${formatarMoeda(realDia, 2, moedaMt5)} · Flut ${formatarMoeda(flutDia, 2, moedaMt5)} · Líq ${formatarMoeda(liqDia, 2, moedaMt5)}${txtOrig ? " | " + txtOrig : ""}`;
                }
                if (executor && executor.parciais_manuais && typeof executor.parciais_manuais === "object") {
                    parciaisManuais = executor.parciais_manuais;
                }
                if (executor && executor.abertas_detalhe && typeof executor.abertas_detalhe === "object") {
                    posicoesSimuladas = executor.abertas_detalhe;
                    renderizarPosicoesSimuladas(posicoesSimuladas);
                    atualizarLinhasOrdensGrafico();
                } else if (executor && executor.parciais_manuais) {
                    atualizarLinhasOrdensGrafico();
                }
                atualizarPlacarAcumulado();
                return;
            }
            if (!executor) {
                ["entradas","acertos","erros","expirados","taxa","pnl"].forEach((campo) => { const alvo = el(`exec-${campo}`); if (alvo) alvo.innerText = "--"; });
                el("exec-atualizacao").innerText = "--:--:--";
                status.innerText = "SEM DADOS";
                status.className = "text-xs font-bold px-2 py-1 rounded bg-[#2a2a2a] text-slate-300";
                el("exec-detalhe").innerText = "Sem leitura em b3:executor:simulado. Suba o executor simulado para começar a medir.";
                return;
            }
            el("exec-entradas").innerText = formatarNumero(executor.entradas || 0);
            el("exec-acertos").innerText = formatarNumero(executor.acertos || 0);
            el("exec-erros").innerText = formatarNumero(executor.erros || 0);
            el("exec-expirados").innerText = formatarNumero(executor.expirados || 0);
            const taxa = Number(executor.taxa_acerto_pct) || 0;
            const elTaxa = el("exec-taxa");
            elTaxa.innerText = `${taxa.toFixed(1).replace(".", ",")}%`;
            elTaxa.className = `text-2xl font-mono font-bold ${taxa >= 50 ? "text-[#00c805]" : "text-[#ff3b30]"}`;
            const elPnl = el("exec-pnl");
            const pnlUsd = (typeof pnlRealizadoUsdTotal === "number") ? pnlRealizadoUsdTotal : null;
            if (pnlUsd === null) {
                elPnl.innerText = "--";
                elPnl.className = "text-2xl font-mono font-bold text-white";
            } else {
                elPnl.innerText = formatarMoeda(pnlUsd, 2);
                elPnl.className = `text-2xl font-mono font-bold ${pnlUsd > 0 ? "text-[#00c805]" : pnlUsd < 0 ? "text-[#ff3b30]" : "text-white"}`;
            }
            const abertas = Number(executor.abertas) || 0;
            const encerradas = (executor.acertos || 0) + (executor.erros || 0) + (executor.expirados || 0);
            status.innerText = abertas > 0 ? `EM POSIÇÃO (${abertas})` : "MONITORANDO";
            status.className = abertas > 0 ? "text-xs font-bold px-2 py-1 rounded bg-amber-500/20 text-amber-300" : "text-xs font-bold px-2 py-1 rounded bg-[#00c805]/20 text-[#00c805]";
            el("exec-atualizacao").innerText = horaDe(executor.atualizado_em);
            const pnlMedioTxt = (pnlUsd !== null && encerradas > 0) ? ` • pnl médio ${formatarMoeda(pnlUsd / encerradas, 2)}` : "";
            el("exec-detalhe").innerText = `${encerradas} encerradas (ordens enviadas ao MT5)${pnlMedioTxt} • abertas ${abertas}`;
            if (executor && executor.parciais_manuais && typeof executor.parciais_manuais === "object") {
                parciaisManuais = executor.parciais_manuais;
            }
            if (executor && executor.abertas_detalhe && typeof executor.abertas_detalhe === "object") {
                posicoesSimuladas = executor.abertas_detalhe;
                renderizarPosicoesSimuladas(posicoesSimuladas);
                atualizarLinhasOrdensGrafico();
            } else if (executor && executor.parciais_manuais) {
                atualizarLinhasOrdensGrafico();
            }
            atualizarPlacarAcumulado();
        }

        function criarCard(ativo) {
            const secao = document.createElement("details");
            secao.id = `card-${ativo}`;
            secao.className = "yf-card overflow-hidden group border border-[#2a2a2a] hover:border-[#3b4252] transition-colors";
            secao.innerHTML = `
                <summary class="list-none cursor-pointer px-4 py-3 flex flex-wrap items-center justify-between gap-3 select-none hover:bg-white/[0.02]">
                    <div class="flex items-center gap-2.5 min-w-[190px]">
                        <span class="text-[#9aa0a6] text-xs transition-transform duration-150 group-open:rotate-90">▶</span>
                        <span class="text-sm font-mono font-bold bg-[#2a2a2a] px-2 py-0.5 rounded text-[#00c805]">${ativo}</span>
                        <span data-campo="status-operacao" class="text-[11px] font-bold px-2 py-0.5 rounded bg-[#2a2a2a] text-slate-300">--</span>
                    </div>
                    <div class="flex flex-wrap items-center gap-4 text-xs font-mono">
                        <span><span class="text-[#9aa0a6]">Preço:</span> <b data-campo="preco" class="text-white">--</b></span>
                        <span><span class="text-[#9aa0a6]">Delta:</span> <b data-campo="delta" class="text-slate-200">0</b></span>
                        <span data-campo="absorcao" class="text-[11px] font-bold px-2 py-0.5 rounded bg-[#2a2a2a] text-slate-300">AGUARDAR</span>
                        <span><span class="text-[#9aa0a6]">Gain:</span> <b data-campo="gain" class="text-slate-300">--%</b></span>
                        <span data-campo="pnl-card" class="font-bold text-[#9aa0a6]">PnL: --</span>
                    </div>
                    <div class="flex items-center gap-1.5" onclick="event.stopPropagation()">
                        <button data-campo="btn-play" onclick="controleAtivo('${ativo}','play')" title="Play: liberar novas entradas" class="px-2 py-1 rounded text-[11px] font-bold cursor-pointer">▶</button>
                        <button data-campo="btn-pause" onclick="controleAtivo('${ativo}','pause')" title="Pause: bloquear novas entradas" class="px-2 py-1 rounded text-[11px] font-bold cursor-pointer">⏸</button>
                        <button onclick="controleAtivo('${ativo}','zerar')" title="Zerar: fechar a posição aberta deste ativo" class="px-2 py-1 rounded bg-[#ff3b30]/20 text-[#ff3b30] hover:bg-[#ff3b30]/30 text-[11px] font-bold cursor-pointer">⏹ Zerar</button>
                    </div>
                </summary>
                <div class="px-4 pb-4 pt-3 border-t border-[#2a2a2a] space-y-2">
                    <div class="bg-[#121212]/60 px-3 py-2.5 rounded-lg border border-[#2a2a2a] flex flex-wrap items-center justify-between gap-3 text-xs font-mono">
                        <span data-campo="spread" class="text-[#9aa0a6]">bid -- / ask --</span>
                        <span data-campo="agressao" class="text-slate-200">C 0 / V 0</span>
                        <span data-campo="taxa" class="text-[#9aa0a6]">0,0 ticks/s</span>
                        <span data-campo="latencia" class="text-[#9aa0a6]">latência --</span>
                        <span data-campo="frescor" class="text-[#9aa0a6]">sem dados</span>
                        <span data-campo="controle" class="text-[11px] text-[#9aa0a6]">estado: PLAY</span>
                    </div>
                    <div class="bg-[#121212]/60 px-3 py-2.5 rounded-lg border border-[#2a2a2a] space-y-2">
                        <div class="flex justify-between text-xs">
                            <span class="text-[#00c805] font-medium">Compra (Bid)</span>
                            <span data-campo="imbalance" class="font-mono text-slate-300">Imbalance: 0.00</span>
                            <span class="text-[#ff3b30] font-medium">Venda (Ask)</span>
                        </div>
                        <div class="w-full h-2.5 bg-[#ff3b30]/40 rounded-full overflow-hidden flex">
                            <div data-campo="barra" class="bg-[#00c805] h-full transition-all duration-150" style="width: 50%"></div>
                        </div>
                        <canvas data-campo="spark" class="w-full h-11 rounded bg-[#121212]/80 border border-[#2a2a2a] block"></canvas>
                    </div>
                    <div class="bg-[#121212]/60 px-3 py-2.5 rounded-lg border border-[#2a2a2a] flex flex-wrap items-center justify-between gap-3 text-xs font-mono">
                        <span><span class="text-[#9aa0a6]">Janela:</span> <b data-campo="janela" class="text-slate-300">0 ticks • 0.0 bps</b></span>
                        <span><span class="text-[#9aa0a6]">PnL Realizado (${ehAtivoB3(ativo) ? "R$" : "US$"}):</span> <b data-campo="pnl-ativo" class="text-slate-300">--</b></span>
                        <div class="flex items-center gap-2">
                            <span class="text-[#9aa0a6]">Bloco Robô:</span>
                            <b data-campo="renko-brick-robo" class="text-white">--</b>
                            <span data-campo="renko-pts" class="text-[11px] text-[#9aa0a6]">-- pts</span>
                            <button type="button" onclick="mostrarAba('ativos')" title="Editar calibração e ver estatísticas na aba Configuração dos Ativos" class="px-2 py-1 rounded bg-[#2a2a2a] hover:bg-[#3a3a3a] text-[11px] font-semibold text-slate-200 cursor-pointer">⚙ Configurar</button>
                        </div>
                    </div>
                </div>
            `;
            return secao;
        }

        function renderizarCard(ativo, dados) {
            const container = document.getElementById("cards-micro");
            let card = document.getElementById(`card-${ativo}`);
                        if (!card) {
                if (container.children.length === 1 && !container.children[0].id.startsWith("card-")) container.innerHTML = "";
                card = criarCard(ativo);
                container.appendChild(card);
                atualizarGainsAtivos();
            }
            const campo = (nome) => card.querySelector(`[data-campo="${nome}"]`);
            campo("preco").innerText = formatarPreco(dados.last);
            campo("spread").innerText = `bid ${formatarPreco(dados.bid)} / ask ${formatarPreco(dados.ask)}`;
            const delta = Number(dados.delta) || 0;
            const elDelta = campo("delta");
            elDelta.innerText = delta > 0 ? `+${formatarNumero(delta)}` : formatarNumero(delta);
            elDelta.className = `text-xl font-mono font-bold ${delta >= 0 ? "text-[#00c805]" : "text-[#ff3b30]"}`;
            campo("agressao").innerText = `C ${formatarNumero(dados.agressao_compra || 0)} / V ${formatarNumero(dados.agressao_venda || 0)}`;
            const imbalance = Number(dados.imbalance) || 0;
            campo("imbalance").innerText = `Imbalance: ${imbalance.toFixed(2)}`;
            campo("barra").style.width = `${Math.max(0, Math.min(100, (imbalance + 1) / 2 * 100))}%`;
            const absorcao = dados.absorcao;
            const elAbsorcao = campo("absorcao");
            const exaustao = dados.exaustao;
            if (absorcao) {
                elAbsorcao.innerText = absorcao.lado === "COMPRA" ? "ABSORÇÃO COMPRA" : "EXAUSTÃO VENDA";
                elAbsorcao.className = `text-xs font-bold px-2 py-0.5 rounded ${absorcao.lado === "COMPRA" ? "bg-[#00c805]/20 text-[#00c805]" : "bg-[#ff3b30]/20 text-[#ff3b30]"}`;
            } else if (exaustao && exaustao.lado) {
                elAbsorcao.innerText = exaustao.lado === "COMPRA" ? "EXAUSTÃO COMPRA" : "EXAUSTÃO VENDA";
                elAbsorcao.className = `text-xs font-bold px-2 py-0.5 rounded ${exaustao.lado === "COMPRA" ? "bg-emerald-500/20 text-emerald-300" : "bg-amber-500/20 text-amber-300"}`;
            } else {
                elAbsorcao.innerText = "SEM SINAL";
                elAbsorcao.className = "text-xs font-bold px-2 py-0.5 rounded bg-[#2a2a2a] text-slate-300";
            }
            const jAg = dados.janela_agressao_ticks != null ? `ag:${dados.janela_agressao_ticks}` : "";
            const tps = dados.ticks_por_seg != null ? `${formatarNumero(dados.ticks_por_seg, 1)}/s` : "";
            const infoFreq = [jAg, tps].filter(Boolean).join(" · ");
            campo("janela").innerText = `${dados.janela_ticks ?? dados.ticks ?? 0} ticks${infoFreq ? ` (${infoFreq})` : ""} • ${formatarNumero(dados.amplitude_bps || 0, 1)} bps`;
            desenharSparkline(card.querySelector('[data-campo="spark"]'), (historico[ativo] || {}).precos || []);
            const elStatus = campo("status-operacao");
            const liberado = dados.pode_operar === true;
            const giroOkCard = giroAtivoLiberado(ativo, dados);
            const pausado = String(controleAtivos[ativo] || "PLAY").toUpperCase() === "PAUSE";
            aplicarEstadoControleCard(card, ativo, pausado);
            atualizarPnlCard(ativo);
            atualizarCampoRenkoCard(ativo);
            if (pausado) {
                elStatus.innerText = "PAUSADO";
                elStatus.className = "text-xs font-bold px-2 py-1 rounded bg-amber-500/20 text-amber-300";
            } else if (dados.pausado_por_operador) {
                elStatus.innerText = "PAUSADO";
                elStatus.className = "text-xs font-bold px-2 py-1 rounded bg-amber-500/20 text-amber-300";
            } else if (liberado) {
                elStatus.innerText = "OPERANDO";
                elStatus.className = "text-xs font-bold px-2 py-1 rounded bg-[#00c805]/20 text-[#00c805]";
            } else if (giroOkCard) {
                elStatus.innerText = "OPERANDO · GIRO";
                elStatus.className = "text-xs font-bold px-2 py-1 rounded bg-[#00c805]/20 text-[#00c805]";
            } else {
                elStatus.innerText = dados.bloqueado_por_comando ? "BLOQUEADO" : "MONITORANDO";
                elStatus.className = "text-xs font-bold px-2 py-1 rounded bg-[#2a2a2a] text-slate-300";
            }
        }

                // ---------- Gains por ativo (conciliado com MT5 real: Telemetria + Giro + Manual) ----------
        async function atualizarGainsAtivos() {
            try {
                const resposta = await fetch(`${API_URL}/api/operacoes?limit=500`);
                if (!resposta.ok) return;
                const dados = await resposta.json();
                ultimasOperacoes = dados;
                if (dados.mt5_posicoes) mt5Dados = dados.mt5_posicoes;
                const diaMt5 = (mt5Dados && mt5Dados.dia && mt5Dados.dia.por_ativo) ? mt5Dados.dia : null;
                const porAtivo = {};
                if (diaMt5) {
                    Object.keys(diaMt5.por_ativo || {}).forEach((a) => {
                        const r = diaMt5.por_ativo[a] || {};
                        porAtivo[a] = {
                            entradas: Number(r.fechados) || 0,
                            acertos: Number(r.wins) || 0,
                            erros: Number(r.losses) || 0,
                            pnl: 0,
                            pnlUsd: Number(r.realizado) || 0,
                        };
                    });
                    pnlRealizadoUsdTotal = Number(diaMt5.realizado) || 0;
                } else {
                    const decisoes = dados.decisoes || [];
                    decisoes.forEach((d) => {
                        const a = (d.ativo || "").toUpperCase();
                        if (!a) return;
                        if (!porAtivo[a]) porAtivo[a] = { entradas: 0, acertos: 0, erros: 0, pnl: 0, pnlUsd: 0 };
                        const g = porAtivo[a];
                        g.entradas++;
                        if (d.resultado === "ACERTO") g.acertos++;
                        else if (d.resultado === "ERRO") g.erros++;
                        if (typeof d.pnl_bps === "number") g.pnl += d.pnl_bps;
                        const usd = pnlUsdDaDecisao(d);
                        if (usd !== null) g.pnlUsd += usd;
                    });
                    pnlRealizadoUsdTotal = Object.values(porAtivo).reduce((s, g) => s + (Number(g.pnlUsd) || 0), 0);
                }
                gainsPorAtivo = porAtivo;
                if (mt5Dados) renderizarMt5Posicoes(mt5Dados);
                atualizarPnlPorOrigem();
                renderizarExecutor(ultimoExecutor);
                posicoesSimuladas = dados.abertas || {};
                renderizarPosicoesSimuladas(posicoesSimuladas);
                atualizarPnlTopo();
                atualizarLinhasOrdensGrafico();
                if (typeof atualizarBoletaProfit === "function") atualizarBoletaProfit();
                Object.keys(porAtivo).forEach((ativo) => {
                    const g = porAtivo[ativo];
                    const card = document.getElementById(`card-${ativo}`);
                    if (!card) return;
                    const campo = (nome) => card.querySelector(`[data-campo="${nome}"]`);
                    const taxa = (g.acertos + g.erros) > 0 ? (g.acertos / (g.acertos + g.erros) * 100) : 0;
                    const elGain = campo("gain");
                    if (elGain) {
                        elGain.innerText = `${taxa.toFixed(1).replace(".", ",")}%`;
                        elGain.className = `text-xs font-mono font-bold ${taxa >= 50 ? "text-[#00c805]" : taxa > 0 ? "text-amber-400" : "text-[#ff3b30]"}`;
                    }
                    const elPnl = campo("pnl-ativo");
                    if (elPnl) {
                        const usd = Number(g.pnlUsd) || 0;
                        elPnl.innerText = formatarMoeda(usd, 2, moedaDoAtivo(ativo));
                        elPnl.className = `text-xs font-mono font-bold ${usd > 0 ? "text-[#00c805]" : usd < 0 ? "text-[#ff3b30]" : "text-slate-300"}`;
                    }
                });
            } catch (erro) {
                // silencioso: nao polui o console
            }
        }

        // ---------- Controle por ativo (operador) ----------
        function aplicarEstadoControleCard(card, ativo, pausado) {
            if (!card) return;
            const elControle = card.querySelector('[data-campo="controle"]');
            if (elControle) {
                elControle.innerText = `estado: ${pausado ? "PAUSADO" : "PLAY"}`;
                elControle.className = `text-[10px] font-mono ml-1 ${pausado ? "text-amber-300" : "text-[#00c805]"}`;
            }
            const btnPlay = card.querySelector('[data-campo="btn-play"]');
            const btnPause = card.querySelector('[data-campo="btn-pause"]');
            if (btnPlay) {
                btnPlay.className = `px-2.5 py-1.5 rounded text-xs font-bold cursor-pointer ${pausado ? "bg-[#00c805]/10 text-[#00c805]/60 hover:bg-[#00c805]/20" : "bg-[#00c805] text-black shadow-[0_0_8px_rgba(0,200,5,0.5)]"}`;
                btnPlay.title = pausado ? "Play: liberar novas entradas" : "Em PLAY: entradas liberadas";
            }
            if (btnPause) {
                btnPause.className = `px-2.5 py-1.5 rounded text-xs font-bold cursor-pointer ${pausado ? "bg-amber-500 text-black shadow-[0_0_8px_rgba(245,158,11,0.5)]" : "bg-amber-500/10 text-amber-300/60 hover:bg-amber-500/20"}`;
                btnPause.title = pausado ? "Em PAUSE: entradas bloqueadas" : "Pause: bloquear novas entradas";
            }
        }
        async function carregarControlesAtivos() {
            try {
                const resposta = await fetch(`${API_URL}/api/controle/ativos`);
                if (!resposta.ok) return;
                const dados = await resposta.json();
                controleAtivos = dados.controle_ativos || {};
                ORDEM_ATIVOS.forEach((ativo) => {
                    const card = document.getElementById(`card-${ativo}`);
                    if (!card) return;
                    const pausado = String(controleAtivos[ativo] || "PLAY").toUpperCase() === "PAUSE";
                    aplicarEstadoControleCard(card, ativo, pausado);
                    const d = estado[ativo];
                    if (d) renderizarCard(ativo, d);
                });
                renderizarCamadas();
            } catch (erro) { /* silencioso */ }
        }
        async function controleAtivo(ativo, acao) {
            try {
                const resposta = await fetch(`${API_URL}/api/controle/ativo`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ ativo, acao }),
                });
                const dados = await resposta.json();
                if (!resposta.ok) throw new Error(dados.detail || `HTTP ${resposta.status}`);
                if (acao === "play" || acao === "pause") {
                    const novo = acao === "play" ? "PLAY" : "PAUSE";
                    const jaEstava = String(controleAtivos[ativo] || "PLAY").toUpperCase() === novo;
                    controleAtivos[ativo] = novo;
                    adicionarLog("CONTROLE", `${ativo}: ${novo === "PLAY" ? "Play" : "Pause"} ${jaEstava ? "(já estava)" : "aplicado"} — ${dados.assinantes_notificados ?? 0} assinante(s) notificado(s).`);
                } else {
                    adicionarLog("CONTROLE", `${ativo}: Zerar enviado — ${dados.assinantes_notificados ?? 0} assinante(s) notificado(s).`);
                }
                await carregarControlesAtivos();
            } catch (erro) {
                adicionarLog("ERRO", `falha no controle ${ativo}/${acao}: ${erro.message}`);
            }        }

        // ---------- Helpers de autorizacao (Telemetria + Giro) ----------
        function ativosAutorizadosGiro() {
            const lista = new Set();
            if (ultimoConfigAtivos && Array.isArray(ultimoConfigAtivos.ativos)) {
                ultimoConfigAtivos.ativos.forEach((it) => {
                    if (it && it.ativo && it.giro_habilitado) lista.add(String(it.ativo).toUpperCase());
                });
            }
            if (!lista.size && giroDados && giroDados.config && Array.isArray(giroDados.config.ativos_permitidos)) {
                giroDados.config.ativos_permitidos.forEach((a) => { if (a) lista.add(String(a).toUpperCase()); });
            }
            if (!lista.size && giroDados && giroDados.ativos) {
                Object.keys(giroDados.ativos).forEach((a) => {
                    const st = giroDados.ativos[a];
                    if (st && st.hedge) lista.add(String(a).toUpperCase());
                });
            }
            return Array.from(lista).sort();
        }
        function giroAtivoHabilitado(ativo) {
            const sym = String(ativo || "").toUpperCase();
            if (!sym) return false;
            if (giroDados && giroDados.ativo === false) return false;
            if (ultimoConfigAtivos && Array.isArray(ultimoConfigAtivos.ativos)) {
                const it = ultimoConfigAtivos.ativos.find((x) => String((x && x.ativo) || "").toUpperCase() === sym);
                if (it && typeof it.giro_habilitado === "boolean") return it.giro_habilitado;
            }
            if (giroDados && giroDados.config && Array.isArray(giroDados.config.ativos_permitidos) && giroDados.config.ativos_permitidos.length) {
                return giroDados.config.ativos_permitidos.map((x) => String(x).toUpperCase()).includes(sym);
            }
            return Boolean(giroDados && giroDados.ativos && giroDados.ativos[sym] && giroDados.ativos[sym].hedge);
        }
        function giroAtivoLiberado(ativo, d) {
            if (!giroAtivoHabilitado(ativo)) return false;
            if (d && d.dentro_horario === false) return false;
            if (d && d.robo_ativo === false) return false;
            if (d && d.bloqueado_por_comando) return false;
            return true;
        }

        // ---------- Camadas (escopo dos sinais à ordem) ----------
        async function carregarCamadas() {
            try {
                const reqs = [fetch(`${API_URL}/api/operacoes?limit=200&todos=true`)];
                if (!ultimoConfigAtivos) reqs.push(fetch(`${API_URL}/api/configuracao/ativos`));
                const [resposta, respCfg] = await Promise.all(reqs);
                if (resposta && resposta.ok) {
                    const dados = await resposta.json();
                    camadasDecisoes = {};
                    (dados.decisoes || []).forEach((d) => {
                        const a = String(d.ativo || "").toUpperCase();
                        if (!a) return;
                        if (!camadasDecisoes[a] || String(d.ts || "") > String(camadasDecisoes[a].ts || "")) {
                            camadasDecisoes[a] = d;
                        }
                    });
                    camadasAbertas = dados.abertas || {};
                }
                if (respCfg && respCfg.ok) {
                    ultimoConfigAtivos = await respCfg.json();
                }
            } catch (erro) { /* silencioso */ }
            renderizarCamadas();
        }

        // ---------- Aba Laboratorio (v1) ----------
        let ultimoLaboratorio = null;
        async function carregarLaboratorio() {
            const badge = document.getElementById("lab-status-fonte");
            try {
                const resp = await fetch(`${API_URL}/api/laboratorio`);
                if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                const dados = await resp.json();
                ultimoLaboratorio = dados;
                renderizarLaboratorio(dados);
                carregarAutoCalibrador();
            } catch (erro) {
                if (badge) {
                    badge.innerText = "sem dados ao vivo";
                    badge.className = "text-[11px] font-bold px-2.5 py-1 rounded bg-amber-500/20 text-amber-300";
                }
                if (ultimoLaboratorio) {
                    renderizarLaboratorio(ultimoLaboratorio);
                } else {
                    const caixa = document.getElementById("lab-cards-ativos");
                    if (caixa) {
                        caixa.innerHTML = `<div class="yf-card p-5 text-sm text-amber-300 col-span-full">Sem dados ao vivo no momento (endpoint /api/laboratorio indisponível).</div>`;
                    }
                }
            }
        }

        function renderizarLaboratorio(dados) {
            if (!dados || typeof dados !== "object") return;
            const esc = (v) => String(v ?? "—").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
            const fontes = dados.fontes_dados || {};
            const aoVivo = Boolean(fontes.telemetria_disponivel);
            const badge = document.getElementById("lab-status-fonte");
            if (badge) {
                if (aoVivo) {
                    badge.innerText = `ao vivo (${fontes.ativos_telemetria || 0} ativo(s))`;
                    badge.className = "text-[11px] font-bold px-2.5 py-1 rounded bg-[#00c805]/20 text-[#00c805]";
                } else {
                    badge.innerText = fontes.status_ao_vivo || "sem dados ao vivo";
                    badge.className = "text-[11px] font-bold px-2.5 py-1 rounded bg-amber-500/20 text-amber-300";
                }
            }

            const regras = dados.regras_gerais || {};
            const metas = dados.metas || regras.metas || {};
            const elRegras = document.getElementById("lab-regras-gerais");
            if (elRegras) {
                elRegras.innerHTML = `
                    <div class="bg-[#121212]/60 p-3 rounded-lg border border-[#2a2a2a]">
                        <div class="text-[10px] uppercase tracking-wider text-[#9aa0a6] font-bold mb-1">Breakeven</div>
                        <div class="text-slate-200">${esc(regras.breakeven)}</div>
                    </div>
                    <div class="bg-[#121212]/60 p-3 rounded-lg border border-[#2a2a2a]">
                        <div class="text-[10px] uppercase tracking-wider text-[#9aa0a6] font-bold mb-1">Entrada padrão</div>
                        <div class="text-slate-200">${esc(regras.entrada_padrao_contratos)} contratos — ${esc(regras.distribuicao_entrada)}</div>
                    </div>
                    <div class="bg-[#121212]/60 p-3 rounded-lg border border-[#2a2a2a]">
                        <div class="text-[10px] uppercase tracking-wider text-[#9aa0a6] font-bold mb-1">Metas por operação / contrato</div>
                        <div class="text-slate-200">Internacional: <strong class="text-emerald-400">${esc(metas.internacional)}</strong> · B3: <strong class="text-emerald-400">${esc(metas.b3)}</strong></div>
                    </div>
                `;
            }

            const obs = document.getElementById("lab-observacao-medicao");
            if (obs && dados.medicao_inicial && dados.medicao_inicial.observacao) {
                obs.innerText = `Observação da medição inicial: ${dados.medicao_inicial.observacao}`;
            }

            const caixa = document.getElementById("lab-cards-ativos");
            if (!caixa) return;
            const ativos = Array.isArray(dados.ativos) ? dados.ativos : [];
            const fmtOpt = (v, suf = "") => (v !== null && v !== undefined && isFinite(Number(v))) ? `${v}${suf}` : "—";

            const renderLinhaAtivo = (item) => {
                const med = item.medicao_inicial || {};
                const vivo = item.ao_vivo || {};
                const csvEst = item.estatisticas_csv || null;
                const cp = item.calibracao_parciais || null;
                const maos = cp && cp.maos ? cp.maos : null;
                const sif = (maos && maos.moeda === "BRL") || item.mercado === "B3" ? "R$" : "US$";
                const medBadge = med.disponivel
                    ? `<span class="text-[10px] font-bold px-1.5 py-0.5 rounded bg-sky-500/20 text-sky-300">Medição inicial</span>`
                    : `<span class="text-[10px] font-bold px-1.5 py-0.5 rounded bg-[#2a2a2a] text-[#9aa0a6]">Medição ao vivo</span>`;
                const trailingBadge = item.trailing_a_calibrar
                    ? `<span class="text-amber-300">${esc(item.trailing)}</span>`
                    : `<span class="text-emerald-400">${esc(item.trailing)}</span>`;

                const resumoLab = cp
                    ? `<span class="text-emerald-300">P1: <b>${esc(cp.p1_pts)}</b> · P2: <b>${esc(cp.p2_pts)}</b> · Alvo: <b>${esc(cp.alvo_pts)}</b></span>`
                    : `<span class="text-slate-400">${esc(item.primeira_parcial)}</span>`;

                const resumoMaos = (maos && maos.minima && maos.media && maos.maxima)
                    ? `<span class="text-sky-200">Mãos: <b>${esc(maos.minima.lote)}</b> / <b class="text-emerald-300">${esc(maos.media.lote)}</b> (${sif} ${esc(maos.media.total_211)}) / <b>${esc(maos.maxima.lote)}</b></span>`
                    : `<span class="text-[#9aa0a6]">${esc(item.meta)}</span>`;

                const resumoAmostras = csvEst && csvEst.n > 0
                    ? `<span class="px-2 py-0.5 rounded bg-[#121212] border border-[#2a2a2a] text-slate-200">${esc(csvEst.n)} trades · WR ${esc(fmtOpt(csvEst.win_rate_real_pct, "%"))}</span>`
                    : `<span class="px-2 py-0.5 rounded bg-[#121212] border border-[#2a2a2a] text-[#9aa0a6]">sem CSV</span>`;

                const csvBloco = csvEst && csvEst.n > 0
                    ? `
                        <div class="bg-[#121212]/70 px-3 py-2.5 rounded-lg border border-emerald-500/25 flex flex-wrap items-center justify-between gap-3 text-[11px] font-mono">
                            <div class="flex items-center gap-2 min-w-[155px]">
                                <span class="text-[10px] uppercase tracking-wider text-emerald-400 font-bold">Histórico CSV</span>
                                <span class="text-slate-300">(${esc(csvEst.n)} trades)</span>
                            </div>
                            <div class="flex flex-wrap items-center gap-x-5 gap-y-1">
                                <span><span class="text-[#9aa0a6]">MFE:</span> <b class="text-emerald-400">${esc(fmtOpt(csvEst.mfe_medio))}</b></span>
                                <span><span class="text-[#9aa0a6]">MAE:</span> <b class="text-rose-400">${esc(fmtOpt(csvEst.mae_medio))}</b></span>
                                <span><span class="text-[#9aa0a6]">P1/P2:</span> <b class="text-white">${esc(fmtOpt(csvEst.p1_pct, "%"))} / ${esc(fmtOpt(csvEst.p2_pct, "%"))}</b></span>
                                <span><span class="text-[#9aa0a6]">TS/WR:</span> <b class="text-slate-200">${esc(fmtOpt(csvEst.trailing_pct, "%"))} / ${esc(fmtOpt(csvEst.win_rate_real_pct, "%"))}</b></span>
                                <span><span class="text-[#9aa0a6]">PnL Real:</span> <b class="${Number(csvEst.pnl_real_medio) >= 0 ? "text-emerald-400" : "text-rose-400"}">${esc(fmtOpt(csvEst.pnl_real_medio))}</b></span>
                                <span><span class="text-[#9aa0a6]">PnL Regr:</span> <b class="${Number(csvEst.pnl_regras_medio) >= 0 ? "text-emerald-400" : "text-amber-300"}">${esc(fmtOpt(csvEst.pnl_regras_medio))}</b></span>
                            </div>
                        </div>
                    `
                    : "";

                const vivoBloco = vivo.disponivel
                    ? `
                        <div class="bg-[#0f172a]/50 px-3 py-2.5 rounded-lg border border-sky-500/25 flex flex-wrap items-center justify-between gap-3 text-[11px] font-mono">
                            <div class="flex items-center gap-2 min-w-[155px]">
                                <span class="text-[10px] uppercase tracking-wider text-sky-300 font-bold">Ao Vivo (Redis)</span>
                                <span class="text-emerald-400">${esc(vivo.velas_m1 || 0)} velas M1</span>
                            </div>
                            <div class="flex flex-wrap items-center gap-x-5 gap-y-1">
                                <span><span class="text-[#9aa0a6]">Last:</span> <b class="text-white">${esc(fmtOpt(vivo.last))}</b></span>
                                <span><span class="text-[#9aa0a6]">Spread:</span> <b class="text-slate-200">${esc(fmtOpt(vivo.spread_bps, " bps"))}</b></span>
                                <span><span class="text-[#9aa0a6]">Delta:</span> <b class="text-slate-200">${esc(fmtOpt(vivo.delta))}</b></span>
                                <span><span class="text-[#9aa0a6]">Bricks (${esc(vivo.brick_ref)}):</span> <b class="text-slate-200">${esc(vivo.bricks_medidos || 0)}</b></span>
                                <span><span class="text-[#9aa0a6]">Conv A/B:</span> <b class="text-emerald-400">${esc(fmtOpt(vivo.conv_alta_pct, "%"))}</b> / <b class="text-rose-400">${esc(fmtOpt(vivo.conv_baixa_pct, "%"))}</b></span>
                                <span><span class="text-[#9aa0a6]">Ext. média:</span> <b class="text-slate-200">${esc(fmtOpt(vivo.extensao_media_pts, " pts"))}</b></span>
                                ${vivo.trailing_sugerido_pts !== null && vivo.trailing_sugerido_pts !== undefined
                                    ? `<span class="text-amber-300 font-bold">TS sug: ${esc(vivo.trailing_sugerido_pts)} pts</span>`
                                    : ""}
                            </div>
                        </div>
                    `
                    : `
                        <div class="bg-[#121212]/40 px-3 py-2 rounded-lg border border-[#2a2a2a] flex items-center justify-between text-[11px] font-mono text-[#9aa0a6]">
                            <span>Ao vivo (Redis):</span>
                            <span>sem dados ao vivo nesta instância</span>
                        </div>
                    `;

                const maosDetalhe = (maos && maos.minima && maos.media && maos.maxima)
                    ? `
                        <div class="bg-emerald-500/10 border border-emerald-500/30 rounded-lg px-3 py-2.5 text-[11px] font-mono flex flex-wrap items-center justify-between gap-3">
                            <div class="space-y-0.5">
                                <div class="font-bold text-[10px] uppercase tracking-wider text-emerald-300">Calibrado Lab (${esc(cp.amostras)} amostras)</div>
                                <div class="text-emerald-200">P1 <b>${esc(cp.p1_pts)}</b> · P2 <b>${esc(cp.p2_pts)}</b> · TS <b>${esc(cp.trailing_dist_pts)}</b> · Alvo <b>${esc(cp.alvo_pts)}</b>${cp.giro_sugerido ? ` · Giros/Lado <b class="text-amber-300">${esc(cp.giro_sugerido.max_lado)}</b> · Esp <b class="text-amber-300">${esc(cp.giro_sugerido.espaco_bricks)}x</b> · Emerg <b class="text-rose-300">-${sif} ${esc(cp.giro_sugerido.stop_emerg_usd)}</b>` : ""}</div>
                            </div>
                            <div class="flex flex-wrap items-center gap-3">
                                <span class="bg-[#121212]/60 rounded px-2.5 py-1">Mín <b>${esc(maos.minima.lote)}</b>: <b class="text-white">${sif} ${esc(maos.minima.total_211)}</b> <span class="text-rose-300">(Stop -${sif} ${esc(maos.minima.stop_ref)})</span></span>
                                <span class="bg-[#121212]/85 border border-emerald-500/35 rounded px-2.5 py-1">Méd <b class="text-emerald-300">${esc(maos.media.lote)}</b>: <b class="text-emerald-300">${sif} ${esc(maos.media.total_211)}</b> <span class="text-rose-300">(Stop -${sif} ${esc(maos.media.stop_ref)})</span></span>
                                <span class="bg-[#121212]/60 rounded px-2.5 py-1">Máx <b>${esc(maos.maxima.lote)}</b>: <b class="text-sky-300">${sif} ${esc(maos.maxima.total_211)}</b> <span class="text-rose-300">(Stop -${sif} ${esc(maos.maxima.stop_ref)})</span></span>
                            </div>
                        </div>
                    `
                    : "";

                return `
                    <details class="yf-card overflow-hidden group border border-[#2a2a2a] hover:border-[#3b4252] transition-colors">
                        <summary class="list-none cursor-pointer px-4 py-3 flex flex-wrap items-center justify-between gap-3 select-none hover:bg-white/[0.02]">
                            <div class="flex items-center gap-3 min-w-[210px]">
                                <span class="text-[#9aa0a6] text-xs transition-transform duration-150 group-open:rotate-90">▶</span>
                                <span class="w-2 h-2 rounded-full ${vivo.disponivel ? "bg-[#00c805]" : "bg-slate-600"}"></span>
                                <div>
                                    <div class="flex items-center gap-2">
                                        <span class="text-sm font-bold text-white font-mono">${esc(item.ativo)}</span>
                                        <span class="text-[10px] font-mono px-1.5 py-0.5 rounded ${item.mercado === "B3" ? "bg-amber-500/15 text-amber-300" : "bg-sky-500/15 text-sky-300"}">${esc(sif)}</span>
                                    </div>
                                    <div class="text-[11px] text-[#9aa0a6]">${esc(item.nome)}</div>
                                </div>
                            </div>
                            <div class="flex flex-wrap items-center gap-3 text-xs font-mono">
                                ${resumoLab}
                                ${resumoMaos}
                                ${resumoAmostras}
                            </div>
                        </summary>
                        <div class="px-4 pb-4 pt-3 border-t border-[#2a2a2a] space-y-2">
                            <div class="bg-[#121212]/60 px-3 py-2.5 rounded-lg border border-[#2a2a2a] flex flex-wrap items-center justify-between gap-3 text-[11px] font-mono">
                                <span class="text-[10px] uppercase tracking-wider text-[#9aa0a6] font-bold min-w-[110px]">Regras 2/1/1</span>
                                <div class="flex flex-wrap items-center gap-x-5 gap-y-1">
                                    <span><span class="text-[#9aa0a6]">Máx:</span> <b class="text-sky-300">${esc(item.posicao_maxima_contratos || 4)} ctrs</b></span>
                                    <span><span class="text-[#9aa0a6]">1ª parcial:</span> <b class="text-white">${esc(item.primeira_parcial)}</b></span>
                                    <span><span class="text-[#9aa0a6]">2ª parcial:</span> <b class="text-white">${esc(item.segunda_parcial_breakeven)}</b></span>
                                    <span><span class="text-[#9aa0a6]">Resto:</span> <b class="text-slate-200">${esc(item.resto)}</b></span>
                                    <span><span class="text-[#9aa0a6]">Trailing:</span> <b>${trailingBadge}</b></span>
                                </div>
                            </div>
                            ${maosDetalhe}
                            ${csvBloco}
                            ${vivoBloco}
                            <div class="bg-[#121212]/50 px-3 py-2 rounded-lg border border-[#2a2a2a] flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono">
                                <div class="flex items-center gap-2">
                                    ${medBadge}
                                    <span class="text-slate-300">${esc(med.resumo)}</span>
                                </div>
                                <span class="text-[10px] text-[#9aa0a6]">Fonte: ${esc(med.fonte)} · Data: ${esc(med.data)}</span>
                            </div>
                        </div>
                    </details>
                `;
            };

            const ativosB3 = ativos.filter((a) => String(a.mercado || "").toUpperCase() === "B3");
            const ativosForex = ativos.filter((a) => String(a.mercado || "").toUpperCase() !== "B3");

            const renderGrupo = (idGrupo, titulo, subtitulo, corBorda, lista) => {
                if (!lista.length) return "";
                return `
                    <div id="${idGrupo}" class="space-y-2">
                        <div class="flex flex-wrap items-center justify-between gap-2 px-1 border-l-4 ${corBorda} pl-3">
                            <div>
                                <h3 class="text-sm font-bold text-white">${titulo} <span class="text-xs font-mono text-[#9aa0a6]">(${lista.length})</span></h3>
                                <p class="text-[11px] text-[#9aa0a6]">${subtitulo}</p>
                            </div>
                            <div class="flex items-center gap-1.5">
                                <button type="button" onclick="alternarGrupoLaboratorio('${idGrupo}', true)" class="px-2 py-1 rounded text-[11px] bg-[#2a2a2a] hover:bg-[#3a3a3a] text-slate-200 cursor-pointer">Expandir</button>
                                <button type="button" onclick="alternarGrupoLaboratorio('${idGrupo}', false)" class="px-2 py-1 rounded text-[11px] bg-[#2a2a2a] hover:bg-[#3a3a3a] text-slate-200 cursor-pointer">Recolher</button>
                            </div>
                        </div>
                        <div class="space-y-2">${lista.map(renderLinhaAtivo).join("")}</div>
                    </div>
                `;
            };

            caixa.innerHTML = [
                renderGrupo(
                    "lab-grupo-forex",
                    "Forex · Índices EUA · Ouro · Cripto (USD)",
                    "Tickmill DEMO 25408677 — clique na linha para expandir regras, histórico CSV e telemetria",
                    "border-sky-400",
                    ativosForex
                ),
                renderGrupo(
                    "lab-grupo-b3",
                    "B3 — Mini Índice & Mini Dólar (BRL)",
                    "XP Investimentos DEMO 50534540 — clique na linha para expandir regras, histórico CSV e telemetria",
                    "border-amber-400",
                    ativosB3
                ),
            ].join("");
        }

        function alternarGrupoLaboratorio(idGrupo, abrir) {
            const grp = document.getElementById(idGrupo);
            if (!grp) return;
            grp.querySelectorAll("details").forEach((d) => { d.open = Boolean(abrir); });
        }

        async function aplicarParciaisLaboratorio() {
            const btn = document.getElementById("btn-lab-aplicar-parciais");
            const textoOrig = btn ? btn.textContent : "";
            if (btn) {
                btn.disabled = true;
                btn.textContent = "⏳ Calibrando (1-2 min)...";
            }
            try {
                const resp = await fetch(`${API_URL}/api/laboratorio/aplicar-parciais`, { method: "POST" });
                const dados = await resp.json();
                if (!resp.ok || !dados.ok) {
                    throw new Error(dados.detail || dados.erro || `HTTP ${resp.status}`);
                }
                adicionarLog("LAB", `Parciais e alvos calibrados aplicados para ${dados.total || 0} ativo(s): ${(dados.aplicados || []).join(", ")}`);
                if (btn) btn.textContent = `✓ Aplicado (${dados.total || 0})`;
                await carregarLaboratorio();
                setTimeout(() => { if (btn) btn.textContent = textoOrig; }, 3500);
            } catch (e) {
                adicionarLog("LAB", `Erro ao calibrar parciais: ${(e && e.message) || e}`);
                if (btn) btn.textContent = "✕ Erro ao calibrar";
                setTimeout(() => { if (btn) btn.textContent = textoOrig; }, 3500);
            } finally {
                if (btn) btn.disabled = false;
            }
        }

        // ---------- Auto-Calibrador por Regime (aba Laboratorio) ----------
        async function carregarAutoCalibrador() {
            try {
                const resp = await fetch(`${API_URL}/api/autocalibrador`);
                if (!resp.ok) return;
                const dados = await resp.json();
                renderizarAutoCalibrador(dados);
            } catch (e) {}
        }

        async function salvarAutoCalConfig(payload) {
            try {
                if (payload && (payload.modo_global === "AUTO" || payload.modo === "AUTO")) {
                    const alvo = payload.ativo ? `o ativo ${payload.ativo}` : "TODOS os ativos";
                    if (!confirm(`Ativar modo AUTO para ${alvo}?\nOs parâmetros efetivos serão ajustados dentro das travas (sem sobrescrever a base manual).`)) {
                        return;
                    }
                }
                const resp = await fetch(`${API_URL}/api/autocalibrador/config`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(payload || {}),
                });
                if (!resp.ok) {
                    const err = await resp.json().catch(() => ({}));
                    throw new Error(err.detail || `HTTP ${resp.status}`);
                }
                adicionarLog("AUTOCAL", `Configuração salva: ${JSON.stringify(payload)}`);
                await carregarAutoCalibrador();
            } catch (e) {
                adicionarLog("AUTOCAL", `Erro ao salvar: ${e && e.message || e}`);
            }
        }

        function renderizarAutoCalibrador(dados) {
            if (!dados || typeof dados !== "object") return;
            const cfg = dados.config || {};
            const est = dados.estado || {};
            const modoGlobal = String(cfg.modo_global || est.modo_global || "SUGERIR").toUpperCase();
            const porAtivoCfg = cfg.por_ativo || {};
            const esc = (v) => String(v ?? "—").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

            const badge = document.getElementById("autocal-modo-badge");
            if (badge) {
                if (modoGlobal === "AUTO") {
                    badge.innerText = "AUTO (ativo c/ travas)";
                    badge.className = "text-[10px] font-bold px-2 py-0.5 rounded bg-[#00c805]/20 text-[#00c805]";
                } else if (modoGlobal === "OFF") {
                    badge.innerText = "OFF (manual fixo)";
                    badge.className = "text-[10px] font-bold px-2 py-0.5 rounded bg-[#2a2a2a] text-slate-300";
                } else {
                    badge.innerText = "SUGERIR (seguro)";
                    badge.className = "text-[10px] font-bold px-2 py-0.5 rounded bg-sky-500/20 text-sky-300";
                }
            }
            const estilizarBtn = (id, ativo, clsOn) => {
                const el = document.getElementById(id);
                if (!el) return;
                el.className = ativo
                    ? `px-2.5 py-1 rounded text-[11px] font-bold ${clsOn} cursor-pointer`
                    : "px-2.5 py-1 rounded text-[11px] font-bold bg-[#2a2a2a] text-slate-300 hover:bg-[#3a3a3a] cursor-pointer";
            };
            estilizarBtn("autocal-btn-off", modoGlobal === "OFF", "bg-slate-600 text-white border border-slate-400/50");
            estilizarBtn("autocal-btn-sug", modoGlobal === "SUGERIR", "bg-sky-500/25 text-sky-200 border border-sky-400/50");
            estilizarBtn("autocal-btn-auto", modoGlobal === "AUTO", "bg-[#00c805]/25 text-[#00c805] border border-[#00c805]/50");

            const chkPausa = document.getElementById("autocal-pausar-extremo");
            if (chkPausa) chkPausa.checked = Boolean(cfg.pausar_extremo);

            const tbl = document.getElementById("autocal-tabela");
            const ativosMap = est.ativos || {};
            const nomes = Object.keys(ativosMap).sort();
            if (tbl) {
                if (!nomes.length) {
                    tbl.innerHTML = `<div class="text-[#9aa0a6] py-2">Aguardando primeiro ciclo do executor (até ~35 s após iniciar).</div>`;
                } else {
                    const corRegime = (r) => {
                        if (r === "FECHADO") return "bg-slate-700/60 text-slate-300 border border-slate-500/40";
                        if (r === "EXTREMO") return "bg-red-500/20 text-red-300 border border-red-400/40";
                        if (r === "ALTA") return "bg-amber-500/20 text-amber-300 border border-amber-400/40";
                        if (r === "BAIXA") return "bg-sky-500/20 text-sky-300 border border-sky-400/40";
                        return "bg-[#2a2a2a] text-slate-200";
                    };
                    const linhas = nomes.map((sym) => {
                        const a = ativosMap[sym] || {};
                        const m = a.metricas || {};
                        const sug = a.sugerido || {};
                        const ef = a.efetivo || {};
                        const segB = sug.seguranca_base || {};
                        const segS = (a.modo === "AUTO" ? ef.seguranca : sug.seguranca) || {};
                        const ovAt = porAtivoCfg[sym] || "HERDAR";
                        const bkBase = Number(sug.brick_base || 0);
                        const bkAlvo = Number((a.modo === "AUTO" ? ef.brick : sug.brick) || 0);
                        const espAlvo = Number((a.modo === "AUTO" ? ef.espaco_bricks : sug.espaco_bricks) || 0);
                        const reg = String(a.regime || "NORMAL");
                        const cand = String(a.candidato || reg);
                        const candTxt = cand !== reg ? ` <span class="text-[10px] text-amber-300">→ ${esc(cand)}</span>` : "";
                        const travaTxt = sug.trava_piso_aplicada ? ' <span class="text-[10px] text-sky-300" title="Piso econômico 2.5× custo RT">(piso)</span>' : "";
                        return `<tr class="border-b border-[#2a2a2a]/60">
                            <td class="py-1.5 pr-2 font-bold text-white">${esc(sym)}</td>
                            <td class="py-1.5 pr-2"><span class="text-[10px] font-bold px-1.5 py-0.5 rounded ${corRegime(reg)}">${esc(reg)}</span>${candTxt}</td>
                            <td class="py-1.5 pr-2 text-right">${Number(m.atr_ratio || 1).toFixed(2)}× / ${Number(m.freq_score || 1).toFixed(2)}×</td>
                            <td class="py-1.5 pr-2 text-right">${Number(m.spread_ratio || 0).toFixed(2)}×</td>
                            <td class="py-1.5 pr-2 text-right">${bkBase > 0 ? bkBase : "—"} → <strong class="${bkAlvo !== bkBase ? "text-amber-300" : "text-slate-200"}">${bkAlvo > 0 ? bkAlvo : "—"}</strong>${travaTxt}</td>
                            <td class="py-1.5 pr-2 text-right">${Number(sug.espaco_base || 0).toFixed(1)}× → ${espAlvo.toFixed(1)}×</td>
                            <td class="py-1.5 pr-2 text-right">${Number(segB.break_even_usd || 0)}/${Number(segB.trailing_gatilho_usd || 0)} → ${Number(segS.break_even_usd || 0)}/${Number(segS.trailing_gatilho_usd || 0)}</td>
                            <td class="py-1.5 text-right">
                                <select class="bg-[#121212] border border-[#333] rounded px-1.5 py-0.5 text-[10px] text-slate-200" onchange="salvarAutoCalConfig({ativo:'${esc(sym)}',modo:this.value})">
                                    <option value="HERDAR"${ovAt === "HERDAR" ? " selected" : ""}>Herdar (${esc(modoGlobal)})</option>
                                    <option value="OFF"${ovAt === "OFF" ? " selected" : ""}>OFF</option>
                                    <option value="SUGERIR"${ovAt === "SUGERIR" ? " selected" : ""}>SUGERIR</option>
                                    <option value="AUTO"${ovAt === "AUTO" ? " selected" : ""}>AUTO</option>
                                </select>
                            </td>
                        </tr>`;
                    }).join("");
                    tbl.innerHTML = `<table class="w-full text-[11px] font-mono">
                        <thead class="text-[#9aa0a6] border-b border-[#2a2a2a]">
                            <tr>
                                <th class="text-left py-1.5 pr-2">Ativo</th>
                                <th class="text-left py-1.5 pr-2">Regime</th>
                                <th class="text-right py-1.5 pr-2">ATR / Freq</th>
                                <th class="text-right py-1.5 pr-2">Spread/RT</th>
                                <th class="text-right py-1.5 pr-2">Brick Base → Efet.</th>
                                <th class="text-right py-1.5 pr-2">Espaço</th>
                                <th class="text-right py-1.5 pr-2">BE/TS Base → Efet.</th>
                                <th class="text-right py-1.5">Modo</th>
                            </tr>
                        </thead>
                        <tbody>${linhas}</tbody>
                    </table>`;
                }
            }

            const histEl = document.getElementById("autocal-hist");
            const hist = Array.isArray(dados.historico) ? dados.historico.slice(0, 8) : [];
            if (histEl) {
                if (!hist.length) {
                    histEl.innerText = "Histórico de trocas: nenhuma mudança de regime confirmada ainda.";
                } else {
                    histEl.innerHTML = `<div class="text-[10px] uppercase tracking-wider text-[#9aa0a6] mb-1">Últimas transições de regime</div>` +
                        hist.map((h) => `<div class="text-[10px] text-slate-300">${esc(horaDe(h.em))} · <strong class="text-white">${esc(h.ativo)}</strong> ${esc(h.de)} → <strong class="text-amber-300">${esc(h.para)}</strong> (${h.aplicado ? "APLICADO" : "SUGERIDO"}) · ${esc(h.motivo)} · brick ${esc(h.brick_base)}→${esc(h.brick_novo)}</div>`).join("");
                }
            }
        }

        const camadasExpandidasUI = new Set();
        function renderizarCamadas() {
            const caixa = document.getElementById("camadas-pipeline");
            if (!caixa) return;
            caixa.querySelectorAll("details[data-cam-ativo]").forEach((det) => {
                const sym = det.getAttribute("data-cam-ativo");
                if (sym) {
                    if (det.open) camadasExpandidasUI.add(sym);
                    else camadasExpandidasUI.delete(sym);
                }
            });
            const status = document.getElementById("camadas-status");
            const ativos = ativosConhecidos.slice();
            if (!ativos.length) return;
            if (status) { status.innerText = `${ativos.length} ativo(s)`; status.className = "text-xs font-bold px-2 py-1 rounded bg-[#00c805]/20 text-[#00c805]"; }
            const esc = (v) => String(v ?? "--").replace(/</g, "&lt;");
            const linhaCamada = (titulo, linhas, cor = "text-slate-300") => `
                <div class="bg-[#121212]/60 px-3 py-2 rounded-lg border border-[#2a2a2a] flex flex-wrap items-center justify-between gap-3">
                    <span class="text-[10px] uppercase tracking-wider text-[#9aa0a6] font-bold min-w-[165px]">${titulo}</span>
                    <div class="font-mono text-[11px] ${cor} flex flex-wrap items-center gap-x-4 gap-y-0.5 flex-1">${linhas.map((l) => `<span>${l}</span>`).join("")}</div>
                </div>`;
            const config = configAtual || {};
            const listaGiroAuth = ativosAutorizadosGiro();
            const moedaAtual = moedaPerfil();
            caixa.innerHTML = ativos.map((ativo) => {
                const d = estado[ativo] || null;
                const dec = camadasDecisoes[ativo] || null;
                const aberta = camadasAbertas[ativo] || null;
                const pausado = String(controleAtivos[ativo] || "PLAY").toUpperCase() === "PAUSE";
                const teleOk = Boolean(d && d.pode_operar);
                const giroHab = giroAtivoHabilitado(ativo);
                const giroOk = giroAtivoLiberado(ativo, d);
                const giroSt = (giroDados && giroDados.ativos && giroDados.ativos[ativo]) ? giroDados.ativos[ativo] : null;
                const hGiro = (giroSt && giroSt.hedge) ? giroSt.hedge : null;
                const ia = iaAtual || {};
                const absorcao = d && d.absorcao ? d.absorcao : null;
                const col1 = d ? [
                    `last ${formatarPreco(Number(d.last) || NaN)}`, 
                    `bid ${formatarPreco(Number(d.bid) || NaN)} / ask ${formatarPreco(Number(d.ask) || NaN)}`, 
                    `vol ${formatarNumero(Number(d.vol) || 0)} · ticks ${d.janela_ticks ?? d.ticks ?? 0}`, 
                    `book ${d.book_util ? "útil" : (d.book_disponivel ? "simétrico" : "sem book")}`,
                ] : ["sem telemetria"];
                const col2 = d ? [
                    `delta ${formatarNumero(Number(d.delta) || 0)}`,
                    `C ${formatarNumero(Number(d.agressao_compra) || 0)} / V ${formatarNumero(Number(d.agressao_venda) || 0)}`,
                    `imbalance ${(Number(d.imbalance) || 0).toFixed(2)}`,
                    `amplitude ${formatarNumero(Number(d.amplitude_bps) || 0, 1)} bps`,
                ] : ["--"];
                const col4 = d ? [
                    `sinal: ${absorcao ? (absorcao.lado === "COMPRA" ? "ABSORÇÃO COMPRA" : "EXAUSTÃO VENDA") : "sem sinal"}`,
                    `delta sinal ${absorcao ? formatarNumero(Number(absorcao.delta) || 0) : "--"}`,
                    `regime local ${esc(d.regime_local || "--")}`,
                    `amplitude sinal ${absorcao ? formatarNumero(Number(absorcao.amplitude_bps) || 0, 1) : "--"} bps`,
                ] : ["--"];
                const colIA = [
                    `regime ${esc(ia.regime || "--")}`,
                    `mão ${ia.multiplicador_mao != null ? Number(ia.multiplicador_mao).toFixed(1) + "x" : "--"}`,
                    `motivo: ${esc((ia.motivo || "--").slice(0, 90))}${(ia.motivo || "").length > 90 ? "..." : ""}`,
                ];
                const col6 = d ? [
                    `telemetria: ${teleOk ? "SIM" : "NÃO"} · giro: ${giroOk ? "SIM" : (giroHab ? "aguardando" : "NÃO")}`,
                    `operar=${d.robo_ativo ? "on" : "off"} · horário=${d.dentro_horario ? "ok" : "fora"} · controle: ${pausado ? "PAUSADO" : "PLAY"}`,
                    `stop ${moedaAtual}: ${Number(config.stop_financeiro_usd) > 0 ? formatarNumero(Number(config.stop_financeiro_usd), 2) : "off"}`,
                    `tel: ${esc((d.ativos_autorizados || []).join(",") || "--")}`,
                    `giro: ${esc(listaGiroAuth.join(",") || "--")}`,
                ] : [`controle: ${pausado ? "PAUSADO" : "PLAY"}`];
                const colGiro = hGiro ? [
                    `GIRO ${hGiro.qtd_compra || 0}C / ${hGiro.qtd_venda || 0}V · flut ${formatarMoeda(Number(hGiro.flutuante_brl) || 0, 2, hGiro.moeda || moedaAtual)}`,
                    `brick ${formatarNumero(Number(hGiro.brick) || 0, Number(hGiro.tick) < 0.01 ? 4 : 2)} · gain ${formatarNumero(Number(hGiro.gain) || 0, Number(hGiro.tick) < 0.01 ? 4 : 2)}${hGiro.straddle ? " · STRADDLE" : ""}`,
                    ...(hGiro.ultimo_evento ? [`último giro: ${esc(hGiro.ultimo_evento.tipo || "--")} · ${esc(String(hGiro.ultimo_evento.em || "").slice(11, 19))}`] : []),
                ] : [];
                const colExec = dec ? [
                    `última tel: ${esc(dec.decisao || "--")} ${esc(dec.lado || "")} ${dec.resultado ? "· " + esc(dec.resultado) : ""}`,
                    `preço ${formatarPreco(Number(dec.preco_saida || dec.preco_entrada) || NaN)}${pnlUsdDaDecisao(dec) !== null ? " · pnl " + formatarUsd(pnlUsdDaDecisao(dec), 2) : ""}`,
                    `motivo: ${esc(dec.motivo || "--")} · ${esc((dec.ts || "").slice(11, 19))}`,
                    `enviado MT5: ${dec.enviado_mt5 ? "SIM" : "não"} · ${esc(dec.modo || "--")}`,
                ] : (colGiro.length ? [] : ["sem decisão registrada"]);
                const colAberta = aberta ? [
                    `ABERTA TEL ${esc(aberta.lado)} @ ${formatarPreco(Number(aberta.preco_entrada) || NaN)}`,
                    `stop ${formatarPreco(Number(aberta.stop) || NaN)} / alvo ${formatarPreco(Number(aberta.alvo) || NaN)}`,
                ] : [];
                const badgeTxt = pausado
                    ? "PAUSADO"
                    : (teleOk && giroOk
                        ? "LIBERADO"
                        : (teleOk
                            ? "LIBERADO · TEL"
                            : (giroOk ? "LIBERADO · GIRO" : "BLOQUEADO")));
                const badgeCls = pausado
                    ? "bg-amber-500/20 text-amber-300"
                    : ((teleOk || giroOk)
                        ? "bg-[#00c805]/20 text-[#00c805]"
                        : "bg-[#2a2a2a] text-slate-300");
                const resumoCam = d
                    ? `<span>last <b class="text-white">${formatarPreco(Number(d.last) || NaN)}</b></span><span>delta <b>${formatarNumero(Number(d.delta) || 0)}</b></span><span>${absorcao ? `<b class="text-[#00c805]">${absorcao.lado === "COMPRA" ? "ABS COMPRA" : "EXAUST VENDA"}</b>` : "sem sinal"}</span>${hGiro ? `<span class="text-sky-300">GIRO ${hGiro.qtd_compra || 0}C/${hGiro.qtd_venda || 0}V</span>` : ""}`
                    : `<span class="text-[#9aa0a6]">sem telemetria</span>`;
                const estaAberta = camadasExpandidasUI.has(ativo) ? " open" : "";
                return `
                    <details data-cam-ativo="${esc(ativo)}"${estaAberta} class="yf-card overflow-hidden group border border-[#2a2a2a] hover:border-[#3b4252] transition-colors">
                        <summary class="list-none cursor-pointer px-4 py-3 flex flex-wrap items-center justify-between gap-3 select-none hover:bg-white/[0.02]">
                            <div class="flex items-center gap-2.5 min-w-[160px]">
                                <span class="text-[#9aa0a6] text-xs transition-transform duration-150 group-open:rotate-90">▶</span>
                                <span class="text-sm font-bold font-mono text-white">${ativo}</span>
                                <span class="text-[11px] font-bold px-2 py-0.5 rounded ${badgeCls}">${badgeTxt}</span>
                            </div>
                            <div class="flex flex-wrap items-center gap-4 text-xs font-mono text-slate-300">
                                ${resumoCam}
                            </div>
                        </summary>
                        <div class="px-4 pb-4 pt-3 border-t border-[#2a2a2a] space-y-1.5">
                            ${linhaCamada("1 · Coleta EA/MT5", col1)}
                            ${linhaCamada("2 · Microestrutura", col2)}
                            ${linhaCamada("4 · Sinal / Absorção", col4, absorcao ? "text-[#00c805]" : "text-slate-300")}
                            ${linhaCamada("3 & 5 · Contexto IA", colIA, "text-indigo-300")}
                            ${linhaCamada("6 · Gestão de Risco", col6)}
                            ${linhaCamada("7 · Executor → Ordem", [...colAberta, ...colGiro, ...colExec], (dec || colGiro.length) ? "text-slate-200" : "text-[#9aa0a6]")}
                        </div>
                    </details>`;
            }).join("");
        }

        // ---------- Sidebar Yahoo ----------
        function renderizarSidebar() {
            const lista = document.getElementById("yf-lista");
            if (!lista) return;
            const ativos = ativosConhecidos.slice();
            lista.innerHTML = "";
            ativos.forEach((ativo) => {
                const d = estado[ativo];
                const preco = d ? Number(d.last) : NaN;
                const serie = (historico[ativo] || {}).precos || [];
                const primeiro = serie.length ? serie[0] : preco;
                const variacao = (isFinite(preco) && isFinite(primeiro) && primeiro) ? (preco - primeiro) : 0;
                const negativo = variacao < 0;
                const item = document.createElement("div");
                item.className = "yf-sidebar-item flex items-center gap-2 px-2 py-2 rounded-lg cursor-pointer " + (ativo === ativoSelecionado ? "selected" : "");
                item.onclick = () => selecionarAtivo(ativo);
                item.innerHTML = `
                    <div class="flex-1 min-w-0">
                        <div class="text-sm font-bold text-white truncate">${ativo}</div>
                        <div class="text-[11px] text-[#9aa0a6] truncate">${d ? (d.ativo || ativo) : "--"}</div>
                    </div>
                    <canvas data-spark="${ativo}" class="w-16 h-8"></canvas>
                    <div class="text-right">
                        <div class="text-sm font-semibold text-white">${isFinite(preco) ? formatarPreco(preco) : "--"}</div>
                        <div class="text-[11px] font-bold px-2 py-0.5 rounded-full ${negativo ? "yf-pill-red" : "yf-pill-green"}">${negativo ? "" : "+"}${formatarNumero(variacao, 2)}</div>
                    </div>
                `;
                lista.appendChild(item);
                desenharSparkline(item.querySelector(`canvas[data-spark="${ativo}"]`), serie);
            });
        }

        function abrirSidebar() {
            const sb = document.getElementById("yf-sidebar");
            const bd = document.getElementById("yf-backdrop");
            if (sb) sb.classList.add("open");
            if (bd) bd.classList.add("open");
        }
        function fecharSidebar() {
            const sb = document.getElementById("yf-sidebar");
            const bd = document.getElementById("yf-backdrop");
            if (sb) sb.classList.remove("open");
            if (bd) bd.classList.remove("open");
        }
        function selecionarAtivo(ativo) {
            ativoSelecionado = ativo;
            viewXStart = 0; viewXCount = null; zoomY = 1; panY = 0;
            const d = estado[ativo];
            renderizarSidebar();
            atualizarHeaderYahoo();
            atualizarControleRenkoGrafico();
            desenharGraficoPrincipal();
            atualizarMacdNoGrafico();
            atualizarMetricas();
            atualizarPnlTopo();
            atualizarIndicadorPainel();
            if (typeof atualizarBoletaProfit === "function") atualizarBoletaProfit();
            fecharSidebar();
        }

        function atualizarHeaderYahoo() {
            const d = estado[ativoSelecionado];
            document.getElementById("yf-ticker").innerText = ativoSelecionado;
            document.getElementById("yf-nome").innerText = d ? (d.ativo || ativoSelecionado) : "--";
            document.getElementById("yf-exchange").innerText = d ? `${d.ativo || ativoSelecionado} · ${casasDecimais(d.last || 0) >= 4 ? "FX" : "INDEX"}` : "--";
            const preco = d ? Number(d.last) : NaN;
            document.getElementById("yf-preco").innerText = isFinite(preco) ? formatarPreco(preco) : "--";
            const serie = (historico[ativoSelecionado] || {}).precos || [];
            const primeiro = serie.length ? serie[0] : preco;
            const variacao = (isFinite(preco) && isFinite(primeiro) && primeiro) ? (preco - primeiro) : 0;
            const elVar = document.getElementById("yf-variacao");
            elVar.innerText = `${variacao > 0 ? "+" : ""}${formatarNumero(variacao, 2)}`;
            elVar.className = `text-lg font-semibold ${variacao >= 0 ? "text-[#00c805]" : "text-[#ff3b30]"}`;
            document.getElementById("yf-fechamento").innerText = isFinite(preco) ? `No Fechamento ${formatarPreco(preco)}` : "No Fechamento";
            document.getElementById("yf-aposcierre").innerText = d && d.ask ? `Após o Fechamento ${formatarPreco(Number(d.ask))}` : "Após o Fechamento";
        }

        // ---------- Timeframes e tipo de grafico (atuam no grafico selecionado) ----------
        function painelExtraAlvo() {
            if (multiGraficoAtivo && painelSelecionado >= 0 && multiPaineis[painelSelecionado]) {
                return multiPaineis[painelSelecionado];
            }
            return null;
        }
        function timeframeDoAlvo() {
            const p = painelExtraAlvo();
            return p ? (p.timeframe || "1m") : timeframeSelecionado;
        }
        function tipoDoAlvo() {
            const p = painelExtraAlvo();
            return p ? (p.tipo || "renko") : tipoGraficoSelecionado;
        }
        function selecionarPainel(indice) {
            if (indice >= 0 && !multiPaineis[indice]) indice = -1;
            if (painelSelecionado === indice) { atualizarSelecaoPaineis(); return; }
            painelSelecionado = indice;
            atualizarSelecaoPaineis();
            atualizarIndicadorPainel();
            renderizarTimeframes();
            renderizarTiposGrafico();
        }
        function atualizarSelecaoPaineis() {
            multiPaineis.forEach((p, i) => {
                if (p.card) p.card.classList.toggle("yf-painel-selecionado", multiGraficoAtivo && painelSelecionado === i);
            });
            const principal = document.getElementById("yf-chart");
            if (principal) principal.classList.toggle("yf-painel-selecionado", multiGraficoAtivo && painelSelecionado < 0);
        }
        // Ativo alvo do bloco visual: painel extra selecionado (multi) ou grafico principal
        function alvoBlocoVisual() {
            const p = painelExtraAlvo();
            if (p) return multiAtivos[painelSelecionado] || ativoSelecionado;
            return ativoSelecionado;
        }
        function atualizarIndicadorPainel() {
            atualizarControleRenkoGrafico();
        }
        function selecionarTimeframe(tf) {
            if (!TIMEFRAMES.includes(tf)) return;
            const p = painelExtraAlvo();
            if (p) {
                p.timeframe = tf;
                p.chave = null;
                renderizarTimeframes();
                desenharExtra(painelSelecionado, true);
                return;
            }
            timeframeSelecionado = tf;
            viewXStart = 0; viewXCount = null; zoomY = 1; panY = 0;
            renderizarTimeframes();
            desenharGraficoPrincipal();
        }
        function selecionarTipoGrafico(tipo) {
            if (!TIPOS_GRAFICO.includes(tipo)) return;
            const p = painelExtraAlvo();
            if (p) {
                p.tipo = tipo;
                p.chave = null;
                renderizarTiposGrafico();
                desenharExtra(painelSelecionado, true);
                return;
            }
            tipoGraficoSelecionado = tipo;
            renderizarTiposGrafico();
            desenharGraficoPrincipal();
        }
        function renderizarTimeframes() {
            const sel = document.getElementById("sel-timeframe");
            if (!sel) return;
            sel.innerHTML = "";
            TIMEFRAMES.forEach((tf) => {
                const opt = document.createElement("option");
                opt.value = tf;
                opt.textContent = tf;
                sel.appendChild(opt);
            });
            sel.value = timeframeDoAlvo();
        }

        function renderizarTiposGrafico() {
            const sel = document.getElementById("sel-tipo-grafico");
            if (!sel) return;
            const rotulos = { linha: "Linha", candle: "Candle", renko: "Renko" };
            sel.innerHTML = "";
            TIPOS_GRAFICO.forEach((tipo) => {
                const opt = document.createElement("option");
                opt.value = tipo;
                opt.textContent = rotulos[tipo] || tipo;
                sel.appendChild(opt);
            });
            sel.value = tipoDoAlvo();
        }

        // ---------- Main chart (TradingView Lightweight Charts) ----------
        function zoomX(fator) {
            const chart = garantirGrafico();
            if (!chart) return;
            const ts = chart.timeScale();
            const range = ts.getVisibleLogicalRange();
            if (!range) { ts.fitContent(); return; }
            const span = range.to - range.from;
            const novoSpan = Math.max(10, Math.min(2000, span / (fator || 1.25)));
            ts.setVisibleLogicalRange({ from: range.to - novoSpan, to: range.to });
        }
        function panX(frac) {
            const chart = garantirGrafico();
            if (!chart) return;
            const ts = chart.timeScale();
            const range = ts.getVisibleLogicalRange();
            if (!range) return;
            const passo = Math.max(5, (range.to - range.from) * 0.2) * (frac > 0 ? 1 : -1);
            ts.setVisibleLogicalRange({ from: range.from + passo, to: range.to + passo });
        }
        function zoomYFn(fator) { /* escala de preco e automatica na biblioteca */ }
        function panYFn(dir) { /* escala de preco e automatica na biblioteca */ }
        function resetView() {
            const chart = garantirGrafico();
            if (chart) chart.timeScale().fitContent();
            desenharGraficoPrincipal(true);
        }

        // ---------- Grafico profissional (TradingView Lightweight Charts) ----------
        let graficoPrincipal = null;
        let serieGrafico = null;
        let chaveSerieAtual = null;
        let ultimoTempoSeriePlotado = 0;
        let rafGraficoPendente = false;
        let rafMacdPendente = false;
        let linhasOrdensGrafico = [];
        let assinaturaOrdensGrafico = "";
        let espelharOrdensAtivo = true;
        try {
            const prefOrd = localStorage.getItem("b3_espelhar_ordens_v1");
            if (prefOrd === "0") espelharOrdensAtivo = false;
        } catch (e) {}

        let macdGraficoAtivo = true;
        try {
            const prefMacd = localStorage.getItem("b3_macd_grafico_v1");
            if (prefMacd === "0") macdGraficoAtivo = false;
            else if (prefMacd === "1") macdGraficoAtivo = true;
        } catch (e) {}
        let serieMacdGrafico = null;
        let serieMacdLinhaGrafico = null;
        let serieMacdSinalGrafico = null;
        let chaveMacdGrafico = null;

        function atualizarBotaoEspelharOrdens() {
            const btn = document.getElementById("btn-espelhar-ordens");
            if (!btn) return;
            btn.innerText = espelharOrdensAtivo ? "Ordens: ON" : "Ordens: OFF";
            btn.className = espelharOrdensAtivo
                ? "px-2 py-1 text-[11px] font-semibold rounded bg-[#00c805]/20 text-[#00c805] hover:opacity-90 cursor-pointer"
                : "px-2 py-1 text-[11px] font-semibold rounded bg-[#2a2a2a] text-[#9aa0a6] hover:bg-[#3a3a3a] cursor-pointer";
        }
        function alternarEspelharOrdens() {
            espelharOrdensAtivo = !espelharOrdensAtivo;
            try { localStorage.setItem("b3_espelhar_ordens_v1", espelharOrdensAtivo ? "1" : "0"); } catch (e) {}
            atualizarBotaoEspelharOrdens();
            atualizarLinhasOrdensGrafico(true);
        }

        function agendarAtualizacaoMacdGrafico() {
            if (rafMacdPendente) return;
            rafMacdPendente = true;
            requestAnimationFrame(() => {
                rafMacdPendente = false;
                atualizarMacdNoGrafico();
            });
        }

        function atualizarMacdNoGrafico() {
            const painel = document.getElementById("macd-painel");
            const viewGrafico = document.getElementById("view-grafico");
            const paginaVisivel = !viewGrafico || !viewGrafico.classList.contains("hidden");
            const mostrar = macdGraficoAtivo && paginaVisivel;
            if (painel) painel.classList.toggle("hidden", !mostrar);
            if (!mostrar) return;
            const canvas = document.getElementById("macd-grafico-canvas");
            const serie = (historico[ativoSelecionado] || {}).macd || [];
            if (canvas && canvas.clientWidth > 0 && canvas.clientHeight > 0) desenharMacdGrafico(canvas);
            const ultimo = serie.length ? serie[serie.length - 1] : 0;
            const el = document.getElementById("macd-valor2");
            if (el) {
                el.innerText = (ultimo >= 0 ? "+" : "") + Number(ultimo).toFixed(4);
                el.className = `text-sm font-mono font-bold ${ultimo >= 0 ? "text-[#00c805]" : "text-[#ff3b30]"}`;
            }
        }


        function atualizarBotaoMacdGrafico() {
            const btn = document.getElementById("btn-macd-grafico");
            if (!btn) return;
            btn.innerText = macdGraficoAtivo ? "MACD: ON" : "MACD: OFF";
            btn.className = macdGraficoAtivo
                ? "px-2 py-1 text-[11px] font-semibold rounded bg-[#00c805]/20 text-[#00c805] hover:opacity-90 cursor-pointer"
                : "px-2 py-1 text-[11px] font-semibold rounded bg-[#2a2a2a] text-[#9aa0a6] hover:bg-[#3a3a3a] cursor-pointer";
        }

        function alternarMacdGrafico() {
            macdGraficoAtivo = !macdGraficoAtivo;
            try { localStorage.setItem("b3_macd_grafico_v1", macdGraficoAtivo ? "1" : "0"); } catch (e) {}
            atualizarBotaoMacdGrafico();
            desenharGraficoPrincipal(true);
            atualizarMacdNoGrafico();
        }

        // ---------- Tela Cheia do Grafico & Sidebar Recolhivel ----------
        let telaCheiaGraficoAtiva = false;
        function notificarResizeGrafico() {
            setTimeout(() => {
                window.dispatchEvent(new Event("resize"));
                if (window.EstudosChart && window.EstudosChart.redesenhar) {
                    try { window.EstudosChart.redesenhar(); } catch (e) {}
                }
            }, 60);
        }
        function atualizarBotaoTelaCheia() {
            const btn = document.getElementById("btn-tela-cheia");
            if (!btn) return;
            btn.innerText = telaCheiaGraficoAtiva ? "✕ Sair Tela Cheia" : "⛶ Tela Cheia";
            btn.className = telaCheiaGraficoAtiva
                ? "px-2 py-1 text-[11px] font-semibold rounded bg-[#ff3b30]/20 text-[#ff3b30] hover:opacity-90 cursor-pointer"
                : "px-2 py-1 text-[11px] font-semibold rounded bg-[#2a2a2a] text-slate-100 hover:bg-[#3a3a3a] cursor-pointer";
        }
        function atualizarResumoTelaCheia() {
            const d = estado[ativoSelecionado];
            const sel = document.getElementById("fs-ativo-select");
            if (sel) {
                const lista = ativosConhecidos.slice();
                const ass = lista.join(",");
                if (sel.dataset.lista !== ass) {
                    sel.dataset.lista = ass;
                    sel.innerHTML = lista.map((a) => `<option value="${a}">${a}</option>`).join("");
                }
                if (ativoSelecionado && sel.value !== ativoSelecionado) sel.value = ativoSelecionado;
            }
            const elPx = document.getElementById("fs-preco");
            const elPnl = document.getElementById("fs-pnl");
            if (elPx) elPx.innerText = (d && isFinite(Number(d.last))) ? formatarPreco(Number(d.last)) : "--";
            if (elPnl) {
                const dia = (mt5Dados && mt5Dados.dia) ? mt5Dados.dia : null;
                if (dia) {
                    const real = Number(dia.realizado) || 0;
                    const flut = Number(dia.flutuante) || 0;
                    const liq = Number(dia.liquido) || (real + flut);
                    const fmt = (v) => ehPerfilB3() ? formatarBrl(v, 2) : formatarUsd(v, 2);
                    elPnl.innerText = `Dia ${fmt(liq)} (R ${fmt(real)} · F ${fmt(flut)})`;
                    elPnl.className = `font-semibold ${liq > 0 ? "text-[#00c805]" : liq < 0 ? "text-[#ff3b30]" : "text-slate-300"}`;
                } else {
                    const r = calcularPnlAtivo(ativoSelecionado);
                    elPnl.innerText = r.curto;
                    elPnl.className = `font-semibold ${r.classe}`;
                }
            }
        }
        let macdPaineisOriginais = [];
        function alternarTelaCheiaGrafico() {
            const card = document.getElementById("yf-chart-card");
            if (!card) return;
            const paineisMacd = ["macd-painel"]
                .map((id) => document.getElementById(id))
                .filter(Boolean);
            telaCheiaGraficoAtiva = !telaCheiaGraficoAtiva;
            if (telaCheiaGraficoAtiva) {
                macdPaineisOriginais = [];
                paineisMacd.forEach((el) => {
                    if (el.parentElement !== card) {
                        const pai = el.parentElement;
                        const indice = Array.prototype.indexOf.call(pai.children, el);
                        macdPaineisOriginais.push({ el, pai, indice });
                        card.appendChild(el);
                    }
                });
            } else if (macdPaineisOriginais.length) {
                macdPaineisOriginais
                    .slice()
                    .sort((a, b) => a.indice - b.indice)
                    .forEach((reg) => {
                        const alvo = reg.pai.children[reg.indice] || null;
                        reg.pai.insertBefore(reg.el, alvo);
                    });
                macdPaineisOriginais = [];
            }
            card.classList.toggle("yf-chart-fullscreen", telaCheiaGraficoAtiva);
            if (telaCheiaGraficoAtiva) atualizarResumoTelaCheia();
            atualizarBotaoTelaCheia();
            notificarResizeGrafico();
            requestAnimationFrame(() => {
                if (graficoPrincipal) desenharGraficoPrincipal(true);
                atualizarMacdNoGrafico();
            });
            setTimeout(() => { if (macdGraficoAtivo) atualizarMacdNoGrafico(); }, 120);
        }
        document.addEventListener("keydown", (ev) => {
            if (ev.altKey && ev.key === "Enter") {
                ev.preventDefault();
                alternarTelaCheiaGrafico();
            } else if (ev.key === "Escape") {
                if (menuPaginasAberto) {
                    fecharMenuPaginas();
                } else if (telaCheiaGraficoAtiva) {
                    alternarTelaCheiaGrafico();
                }
            }
        });
        function alternarSidebarDesktop() {
            const recolhida = document.body.classList.toggle("sidebar-recolhida");
            try { localStorage.setItem("b3_sidebar_recolhida_v1", recolhida ? "1" : "0"); } catch (e) {}
            notificarResizeGrafico();
        }
        try {
            if (localStorage.getItem("b3_sidebar_recolhida_v1") === "1") {
                document.body.classList.add("sidebar-recolhida");
            }
        } catch (e) {}
        function limparLinhasOrdensGrafico() {
            if (serieGrafico && linhasOrdensGrafico.length) {
                linhasOrdensGrafico.forEach((pl) => {
                    try { serieGrafico.removePriceLine(pl); } catch (e) {}
                });
            }
            linhasOrdensGrafico = [];
            assinaturaOrdensGrafico = "";
            if (window.EstudosChart && window.EstudosChart.definirEtiquetasOrdens) {
                window.EstudosChart.definirEtiquetasOrdens([]);
            }
        }
        function montarDescricoesOrdensAtivo(ativo) {
            const sym = String(ativo || "").toUpperCase();
            if (!sym || !espelharOrdensAtivo) return [];
            const linhas = [];
            const LS = (typeof LightweightCharts !== "undefined" && LightweightCharts.LineStyle)
                ? LightweightCharts.LineStyle
                : { Solid: 0, Dotted: 1, Dashed: 2 };

            // 1) Posicoes reais/demo do MT5 (fonte unica de verdade: Giro + Manuais do mesmo lado compartilham PM)
            const moedaMt5 = (mt5Dados && mt5Dados.moeda) ? String(mt5Dados.moeda).toUpperCase() : moedaDoAtivo(sym);
            const simbMoeda = simboloMoeda(moedaMt5);
            const temMt5Real = Boolean(mt5Dados && Array.isArray(mt5Dados.posicoes));
            const ehPosGiroMt5 = (p) => {
                const orig = String(p.origem || "").toUpperCase();
                if (orig === "TENDENCIA_NOVA") return false;
                if (orig === "GIRO") return true;
                const cm = String(p.comentario || p.comment || "").toUpperCase();
                if (cm.includes("TENDENCIANOVA")) return false;
                return cm.includes("GIRO") || Number(p.magic || 0) >= 20500000;
            };
            const ehPosManualMt5 = (p) => {
                const orig = String(p.origem || "").toUpperCase();
                if (orig === "MANUAL") return true;
                if (orig === "GIRO" || orig === "TELEMETRIA" || orig === "MACD" || orig === "TENDENCIA_NOVA") return false;
                const cm = String(p.comentario || p.comment || "").toUpperCase();
                return Number(p.magic || 0) === 0 && !cm.includes("GIRO") && !cm.includes("PONTEMACB3");
            };
            const ladoNormMt5 = (p) => {
                const l = String(p.lado || "").toUpperCase();
                return (l === "COMPRA" || l === "BUY") ? "COMPRA" : "VENDA";
            };
            const posReaisTodas = (temMt5Real ? mt5Dados.posicoes : [])
                .filter((p) => String(p.ativo || p.simbolo || "").toUpperCase() === sym);
            const temGiroLadoMt5 = {
                COMPRA: posReaisTodas.some((p) => ehPosGiroMt5(p) && ladoNormMt5(p) === "COMPRA"),
                VENDA: posReaisTodas.some((p) => ehPosGiroMt5(p) && ladoNormMt5(p) === "VENDA"),
            };
            // Telemetria real do MT5 (nao Giro e nao Manual)
            const posTeleMt5 = posReaisTodas.filter((p) => !ehPosGiroMt5(p) && !ehPosManualMt5(p));
            // Todas as ordens MANUAIS do ativo: sempre visiveis no grafico com etiqueta propria
            // (quando ha Giro no mesmo lado, o PM/TP PM unificado do Giro continua sendo respeitado,
            // e a etiqueta MAN mostra o PM/PnL exclusivo das manuais sem duplicar linhas de STOP/TP).
            const posManuaisTodas = posReaisTodas.filter((p) => ehPosManualMt5(p));
            const posReais = posTeleMt5;

            // Paleta ProfitChart das ordens: compra=verde, venda=vermelho, stop=ambar, parcial/TP=azul-ciano
            const COR_COMPRA = "#00b84a";
            const COR_VENDA = "#e03131";
            const COR_STOP = "#f59e0b";
            const COR_PARCIAL = "#38bdf8";

            posTeleMt5.forEach((p) => {
                const entrada = Number(p.preco_entrada);
                const stop = Number(p.stop);
                const alvo = Number(p.alvo);
                const compra = ladoNormMt5(p) === "COMPRA";
                const pnl = (Number(p.lucro_usd) || 0) + (Number(p.swap_usd) || 0);
                const pnlTxt = `${pnl >= 0 ? "+" : "-"}${simbMoeda} ${formatarNumero(Math.abs(pnl), 2)}`;
                const loteTxt = formatarNumero(Number(p.lote) || 0, Number(p.lote) >= 1 ? 0 : 2);
                const corEntrada = compra ? COR_COMPRA : COR_VENDA;

                const ticketNum = Number(p.ticket) || 0;
                const baseMeta = ticketNum > 0 ? {
                    tickets: [ticketNum],
                    ativo: sym,
                    lado: compra ? "COMPRA" : "VENDA",
                    precoEntrada: entrada,
                    lote: Number(p.lote) || 0,
                    origem: "TELEMETRIA",
                } : null;

                const origTele = String(p.origem || "").toUpperCase();
                const prefixoTele = origTele === "TENDENCIA_NOVA" ? "TEND" : (sym === "BTCUSD" ? "MACD" : "MT5");
                if (isFinite(entrada) && entrada > 0) {
                    linhas.push({
                        price: entrada,
                        color: corEntrada,
                        lineWidth: 1,
                        lineStyle: LS.Solid,
                        axisLabelVisible: true,
                        title: `${prefixoTele} ${compra ? "C" : "V"} ${loteTxt} (${pnlTxt})`,
                        meta: baseMeta ? { ...baseMeta, tipo: "ENTRADA", chave: `ENT-${ticketNum}` } : null,
                    });
                }
                if (isFinite(stop) && stop > 0) {
                    linhas.push({
                        price: stop,
                        color: COR_STOP,
                        lineWidth: 1,
                        lineStyle: LS.Dashed,
                        axisLabelVisible: true,
                        title: "STOP",
                        meta: baseMeta ? { ...baseMeta, tipo: "SL", chave: `SL-${ticketNum}` } : null,
                    });
                }
                if (isFinite(alvo) && alvo > 0) {
                    linhas.push({
                        price: alvo,
                        color: COR_PARCIAL,
                        lineWidth: 1,
                        lineStyle: LS.Dotted,
                        axisLabelVisible: true,
                        title: "TP",
                        meta: baseMeta ? { ...baseMeta, tipo: "TP", chave: `TP-${ticketNum}` } : null,
                    });
                }
            });

            // 1a-bis) Linhas projetadas das saidas parciais automaticas (2/1/1)
            const posSimAtivo = (posicoesSimuladas && typeof posicoesSimuladas === "object")
                ? (posicoesSimuladas[sym] || null)
                : null;
            if (posTeleMt5.length > 0 && posSimAtivo) {
                const pxP1 = Number(posSimAtivo.parcial_p1_preco);
                const pxP2 = Number(posSimAtivo.parcial_p2_preco);
                if (!posSimAtivo.parcial_p1_feita && isFinite(pxP1) && pxP1 > 0) {
                    linhas.push({
                        price: pxP1,
                        color: COR_PARCIAL,
                        lineWidth: 1,
                        lineStyle: LS.Dashed,
                        axisLabelVisible: true,
                        title: "PARCIAL P1 (50%)",
                    });
                }
                if (!posSimAtivo.parcial_p2_feita && isFinite(pxP2) && pxP2 > 0) {
                    linhas.push({
                        price: pxP2,
                        color: COR_PARCIAL,
                        lineWidth: 1,
                        lineStyle: LS.Dotted,
                        axisLabelVisible: true,
                        title: "PARCIAL P2 (25%)",
                    });
                }
            }

            // 1b) Ordens MANUAIS da boleta/MT5: sempre visiveis com etiqueta propria (PM quando >= 2 no mesmo lado)
            ["COMPRA", "VENDA"].forEach((ladoMan) => {
                const grp = posManuaisTodas.filter((p) => ladoNormMt5(p) === ladoMan);
                if (!grp.length) return;
                const temGiroMesmoLado = Boolean(temGiroLadoMt5[ladoMan]);
                const compra = ladoMan === "COMPRA";
                const corEntrada = compra ? COR_COMPRA : COR_VENDA;
                const ticketsMan = grp.map((p) => Number(p.ticket)).filter((t) => t > 0);
                let somaPxLt = 0;
                let somaLt = 0;
                let somaPnl = 0;
                const sls = [];
                const tps = [];
                grp.forEach((p) => {
                    const ent = Number(p.preco_entrada);
                    const lt = Number(p.lote) || 0;
                    if (isFinite(ent) && ent > 0 && lt > 0) {
                        somaPxLt += ent * lt;
                        somaLt += lt;
                    }
                    somaPnl += (Number(p.lucro_usd) || 0) + (Number(p.swap_usd) || 0);
                    const slv = Number(p.stop);
                    const tpv = Number(p.alvo);
                    if (isFinite(slv) && slv > 0) sls.push(slv);
                    if (isFinite(tpv) && tpv > 0) tps.push(tpv);
                });
                const pmMan = somaLt > 0 ? (somaPxLt / somaLt) : Number(grp[0].preco_entrada);
                const pnlTxt = `${somaPnl >= 0 ? "+" : "-"}${simbMoeda} ${formatarNumero(Math.abs(somaPnl), 2)}`;
                const loteTxt = formatarNumero(somaLt, somaLt >= 1 && Math.abs(somaLt - Math.round(somaLt)) < 1e-6 ? 0 : 2);
                const metaMan = ticketsMan.length ? {
                    tickets: ticketsMan,
                    ativo: sym,
                    lado: ladoMan,
                    precoEntrada: pmMan,
                    lote: somaLt,
                    origem: "MANUAL",
                } : null;
                const sufixoGiroMan = temGiroMesmoLado ? " · no GIRO" : "";
                const tituloMan = grp.length > 1
                    ? `MAN ${compra ? "C" : "V"} ${grp.length}x PM (${loteTxt}) (${pnlTxt}${sufixoGiroMan})`
                    : `MAN ${compra ? "C" : "V"} ${loteTxt} (${pnlTxt}${sufixoGiroMan})`;
                if (isFinite(pmMan) && pmMan > 0) {
                    linhas.push({
                        price: pmMan,
                        color: corEntrada,
                        lineWidth: 1,
                        lineStyle: LS.Solid,
                        axisLabelVisible: true,
                        title: tituloMan,
                        meta: metaMan ? { ...metaMan, tipo: "ENTRADA", chave: `MAN-ENT-${ladoMan}-${ticketsMan.join("_")}` } : null,
                    });
                }
                if (!temGiroMesmoLado && sls.length) {
                    const slRef = compra ? Math.max(...sls) : Math.min(...sls);
                    linhas.push({
                        price: slRef,
                        color: COR_STOP,
                        lineWidth: 1,
                        lineStyle: LS.Dashed,
                        axisLabelVisible: true,
                        title: grp.length > 1 ? `STOP MAN ${compra ? "C" : "V"}` : "STOP",
                        meta: metaMan ? { ...metaMan, tipo: "SL", chave: `MAN-SL-${ladoMan}-${ticketsMan.join("_")}` } : null,
                    });
                }
                if (!temGiroMesmoLado && tps.length) {
                    const tpRef = compra ? Math.min(...tps) : Math.max(...tps);
                    linhas.push({
                        price: tpRef,
                        color: COR_PARCIAL,
                        lineWidth: 1,
                        lineStyle: LS.Dotted,
                        axisLabelVisible: true,
                        title: grp.length > 1 ? `TP MAN ${compra ? "C" : "V"}` : "TP",
                        meta: metaMan ? { ...metaMan, tipo: "TP", chave: `MAN-TP-${ladoMan}-${ticketsMan.join("_")}` } : null,
                    });
                }
                if (parciaisManuais && typeof parciaisManuais === "object") {
                    ticketsMan.forEach((tkM) => {
                        const pmInfo = parciaisManuais[String(tkM)];
                        if (!pmInfo) return;
                        const pxP1M = Number(pmInfo.parcial_p1_preco);
                        const pxP2M = Number(pmInfo.parcial_p2_preco);
                        if (!pmInfo.parcial_p1_feita && isFinite(pxP1M) && pxP1M > 0) {
                            linhas.push({
                                price: pxP1M,
                                color: COR_PARCIAL,
                                lineWidth: 1,
                                lineStyle: LS.Dashed,
                                axisLabelVisible: true,
                                title: "PARCIAL P1 (50%)",
                            });
                        }
                        if (!pmInfo.parcial_p2_feita && isFinite(pxP2M) && pxP2M > 0) {
                            linhas.push({
                                price: pxP2M,
                                color: COR_PARCIAL,
                                lineWidth: 1,
                                lineStyle: LS.Dotted,
                                axisLabelVisible: true,
                                title: "PARCIAL P2 (25%)",
                            });
                        }
                    });
                }
            });

            // 2) Ordens pendentes do MT5 (quando disponiveis em mt5Dados.ordens)
            const ordPend = ((mt5Dados && Array.isArray(mt5Dados.ordens)) ? mt5Dados.ordens : [])
                .filter((o) => String(o.ativo || o.simbolo || "").toUpperCase() === sym);
            ordPend.forEach((o) => {
                const px = Number(o.preco_abertura);
                const tipoTxt = String(o.tipo || "PEND").toUpperCase();
                const compra = tipoTxt.includes("BUY") || tipoTxt.includes("COMPRA");
                const volPend = Number(o.lote) || 0;
                const tkPend = Number(o.ticket) || 0;
                const loteTxt = formatarNumero(volPend, volPend >= 1 ? 0 : 2);
                if (isFinite(px) && px > 0) {
                    linhas.push({
                        price: px,
                        color: compra ? COR_COMPRA : COR_VENDA,
                        lineWidth: 1,
                        lineStyle: LS.Dotted,
                        axisLabelVisible: true,
                        title: `${tipoTxt} ${loteTxt}`,
                        meta: tkPend > 0 ? {
                            tickets: [tkPend],
                            ativo: sym,
                            lado: compra ? "COMPRA" : "VENDA",
                            precoEntrada: px,
                            lote: volPend,
                            origem: "MANUAL_PENDENTE",
                            tipo: "PENDENTE",
                            chave: `PEND-${tkPend}`,
                        } : null,
                    });
                }
            });

            // 3) Giro Hedge Renko (+ ordens MANUAIS abertas no mesmo lado entram no PM e TP PM unificados)
            const giroAtivo = (giroDados && giroDados.ativos && giroDados.ativos[sym]) ? giroDados.ativos[sym] : null;
            const hedge = giroAtivo && giroAtivo.hedge ? giroAtivo.hedge : null;
            let temHedge = false;
            if (hedge || temGiroLadoMt5.COMPRA || temGiroLadoMt5.VENDA) {
                const abertasH = (hedge && Array.isArray(hedge.abertas)) ? hedge.abertas : [];
                const maxLadoH = (hedge && Number(hedge.max_por_lado)) || 5;
                const adicionarLadoHedge = (ehCompra) => {
                    const ladoAlvo = ehCompra ? "COMPRA" : "VENDA";
                    const posGiroLado = posReaisTodas.filter(
                        (p) => ehPosGiroMt5(p) && ladoNormMt5(p) === ladoAlvo
                    );
                    const posManLado = posGiroLado.length
                        ? posReaisTodas.filter((p) => ehPosManualMt5(p) && ladoNormMt5(p) === ladoAlvo)
                        : [];
                    const posLadoComb = posGiroLado.concat(posManLado);

                    // Fonte unica de verdade: quando o MT5 real esta disponivel e nao ha mais posicoes
                    // abertas nesse lado, nunca desenhar linhas/parciais fantasma de hedge.abertas.
                    if (temMt5Real && !posLadoComb.length) return;

                    const lista = temMt5Real
                        ? posLadoComb
                        : abertasH.filter((p) => String(p.lado || "").toUpperCase() === ladoAlvo);
                    if (!lista.length) return;

                    let somaPxLote = 0;
                    let somaLote = 0;
                    let somaBrl = 0;
                    const tps = [];
                    lista.forEach((p) => {
                        const ent = Number(p.preco_entrada);
                        const lt = Number(p.lote) || 1;
                        if (isFinite(ent) && ent > 0) {
                            somaPxLote += ent * lt;
                            somaLote += lt;
                        }
                        if (temMt5Real) {
                            somaBrl += (Number(p.lucro_usd) || 0) + (Number(p.swap_usd) || 0);
                            const tpv = Number(p.alvo);
                            if (isFinite(tpv) && tpv > 0) tps.push(tpv);
                        } else {
                            somaBrl += Number(p.pnl_brl) || 0;
                            const tpv = Number(p.preco_alvo);
                            if (isFinite(tpv) && tpv > 0) tps.push(tpv);
                        }
                    });
                    const pm = somaLote > 0
                        ? (somaPxLote / somaLote)
                        : Number(hedge ? (ehCompra ? hedge.pm_compra : hedge.pm_venda) : NaN);
                    const ticketsLado = posLadoComb.map((p) => Number(p.ticket)).filter((t) => t > 0);
                    const slsMt5 = posLadoComb.map((p) => Number(p.stop)).filter((v) => isFinite(v) && v > 0);
                    const tpsMt5 = posLadoComb.map((p) => Number(p.alvo)).filter((v) => isFinite(v) && v > 0);
                    const temManualNoLado = posManLado.length > 0;
                    const metaGiroBase = ticketsLado.length ? {
                        tickets: ticketsLado,
                        ativo: sym,
                        lado: ladoAlvo,
                        precoEntrada: pm,
                        lote: somaLote,
                        origem: temManualNoLado ? "GIRO+MANUAL" : "GIRO",
                    } : null;

                    if (isFinite(pm) && pm > 0) {
                        temHedge = true;
                        const moedaH = String((hedge && hedge.moeda) || moedaMt5 || moedaDoAtivo(sym)).toUpperCase();
                        const simbH = simboloMoeda(moedaH);
                        const pnlStr = `${somaBrl >= 0 ? "+" : "-"}${simbH} ${formatarNumero(Math.abs(somaBrl), 2)}`;
                        const qtdTag = lista.length > 1 ? `${lista.length}/${maxLadoH} PM` : `1/${maxLadoH}`;
                        const prefGiro = temManualNoLado ? "GIRO+MAN" : "GIRO";
                        linhas.push({
                            price: pm,
                            color: ehCompra ? COR_COMPRA : COR_VENDA,
                            lineWidth: 1,
                            lineStyle: LS.Solid,
                            axisLabelVisible: true,
                            title: `${prefGiro} ${ehCompra ? "C" : "V"} ${qtdTag} (${pnlStr})`,
                            meta: metaGiroBase ? { ...metaGiroBase, tipo: "ENTRADA", chave: `GIRO-ENT-${ladoAlvo}-${ticketsLado.join("_")}` } : null,
                        });
                    }
                    const listaTpsEf = temMt5Real ? tpsMt5 : tps;
                    if (listaTpsEf.length) {
                        // TP do Giro tratado como parcial em branco (unificado no PM quando >= 2 pernas)
                        const proxTp = ehCompra ? Math.min(...listaTpsEf) : Math.max(...listaTpsEf);
                        const tituloTp = lista.length > 1
                            ? `PARCIAL PM ${ehCompra ? "C" : "V"} (${lista.length}/${maxLadoH})`
                            : `PARCIAL ${ehCompra ? "C" : "V"}`;
                        linhas.push({
                            price: proxTp,
                            color: COR_PARCIAL,
                            lineWidth: 1,
                            lineStyle: LS.Dotted,
                            axisLabelVisible: true,
                            title: tituloTp,
                            meta: metaGiroBase ? { ...metaGiroBase, tipo: "TP", chave: `GIRO-TP-${ladoAlvo}-${ticketsLado.join("_")}` } : null,
                        });
                    }
                    if (slsMt5.length) {
                        const proxSl = ehCompra ? Math.max(...slsMt5) : Math.min(...slsMt5);
                        linhas.push({
                            price: proxSl,
                            color: COR_STOP,
                            lineWidth: 1,
                            lineStyle: LS.Dashed,
                            axisLabelVisible: true,
                            title: `STOP GIRO ${ehCompra ? "C" : "V"}`,
                            meta: metaGiroBase ? { ...metaGiroBase, tipo: "SL", chave: `GIRO-SL-${ladoAlvo}-${ticketsLado.join("_")}` } : null,
                        });
                    }
                };
                adicionarLadoHedge(true);
                adicionarLadoHedge(false);

                // Zonas de exaustao ativas via telemetria (bloqueio de topo/fundo)
                const zTopo = hedge.zona_topo;
                if (zTopo && isFinite(Number(zTopo.preco)) && Number(zTopo.preco) > 0) {
                    linhas.push({
                        price: Number(zTopo.preco),
                        color: "#e879f9",
                        lineWidth: 1,
                        lineStyle: LS.Dotted,
                        axisLabelVisible: true,
                        title: `EXAUSTÃO TOPO (${zTopo.origem || "FLUXO"})`,
                    });
                }
                const zFundo = hedge.zona_fundo;
                if (zFundo && isFinite(Number(zFundo.preco)) && Number(zFundo.preco) > 0) {
                    linhas.push({
                        price: Number(zFundo.preco),
                        color: "#22d3ee",
                        lineWidth: 1,
                        lineStyle: LS.Dotted,
                        axisLabelVisible: true,
                        title: `EXAUSTÃO FUNDO (${zFundo.origem || "FLUXO"})`,
                    });
                }

                const pendH = hedge.pendente;
                if (pendH && isFinite(Number(pendH.preco)) && Number(pendH.preco) > 0) {
                    const compra = String(pendH.lado || "").toUpperCase() === "COMPRA";
                    linhas.push({
                        price: Number(pendH.preco),
                        color: compra ? COR_COMPRA : COR_VENDA,
                        lineWidth: 1,
                        lineStyle: LS.Dotted,
                        axisLabelVisible: true,
                        title: `LIM ${compra ? "C" : "V"}`,
                    });
                }
            }

            // 4) Ordem da Telemetria / Absorcao no executor (exibida SEMPRE junto com o Giro quando nao ha ordem MT5 espelhada)
            if (!posReais.length && posicoesSimuladas && posicoesSimuladas[sym]) {
                const ps = posicoesSimuladas[sym];
                const ehMacdZero = String(ps.origem || "").toUpperCase() === "MACD_ZERO";
                const ent = Number(ps.preco_entrada);
                const sl = Number(ps.stop);
                const tp = Number(ps.alvo);
                const compra = String(ps.lado || "").toUpperCase() === "COMPRA";
                const beAtivo = Boolean(ps.breakeven_ativo);
                const simPnl = calcularPnlSimuladoAbertoAtivo(sym);
                const pnlTxt = simPnl
                    ? ` (${simPnl.moeda === "BRL" ? formatarBrl(simPnl.valor, 2) : formatarUsd(simPnl.valor, 2)})`
                    : "";
                if (isFinite(ent) && ent > 0) {
                    linhas.push({
                        price: ent,
                        color: compra ? COR_COMPRA : COR_VENDA,
                        lineWidth: 1,
                        lineStyle: LS.Solid,
                        axisLabelVisible: true,
                        title: `${ehMacdZero ? "MACD" : "TEL"} ${compra ? "C" : "V"}${pnlTxt}`,
                        meta: {
                            simulada: true,
                            tickets: [],
                            ativo: sym,
                            lado: compra ? "COMPRA" : "VENDA",
                            precoEntrada: ent,
                            origem: "TELEMETRIA_SIM",
                            tipo: "ENTRADA",
                            chave: `TEL-ENT-${sym}`,
                        },
                    });
                }
                if (isFinite(sl) && sl > 0) {
                    linhas.push({
                        price: sl,
                        color: COR_STOP,
                        lineWidth: 1,
                        lineStyle: LS.Dashed,
                        axisLabelVisible: true,
                        title: beAtivo ? "BE" : "STOP",
                    });
                }
                if (isFinite(tp) && tp > 0) {
                    linhas.push({
                        price: tp,
                        color: COR_PARCIAL,
                        lineWidth: 1,
                        lineStyle: LS.Dotted,
                        axisLabelVisible: true,
                        title: "TP",
                    });
                }
            }
            return linhas;
        }
        function atualizarLinhasOrdensGrafico(forcar = false) {
            if (!serieGrafico) return;
            const descricoes = montarDescricoesOrdensAtivo(ativoSelecionado);
            const novaAssinatura = `${chaveSerieAtual || ""}|${JSON.stringify(descricoes)}`;
            if (!forcar && novaAssinatura === assinaturaOrdensGrafico) return;
            limparLinhasOrdensGrafico();
            assinaturaOrdensGrafico = novaAssinatura;
            const etiquetasEsq = [];
            descricoes.forEach((cfg) => {
                try {
                    const cor = cfg.color || "#00c805";
                    const ehEscuro = cor === "#ff3b30";
                    const meta = cfg.meta || null;
                    if (cfg.title) {
                        etiquetasEsq.push({
                            price: cfg.price,
                            color: cor,
                            label: cfg.title,
                            fg: ehEscuro ? "#ffffff" : "#0b0b0b",
                            ...(meta || {}),
                        });
                    }
                    // Linha horizontal e preco no eixo direito ficam nativos; texto vai para a lateral esquerda.
                    const { meta: _ignMeta, ...cfgLinha } = cfg;
                    const pl = serieGrafico.createPriceLine({ ...cfgLinha, title: "" });
                    if (pl) linhasOrdensGrafico.push(pl);
                } catch (e) {}
            });
            if (window.EstudosChart && window.EstudosChart.definirEtiquetasOrdens) {
                window.EstudosChart.definirEtiquetasOrdens(etiquetasEsq);
            }
        }

        // ---------- Acoes interativas no grafico (arrastar SL/TP e fechar no X) ----------
        let toastGraficoTimer = null;
        function mostrarToastGrafico(msg, ok = true) {
            const container = document.getElementById("yf-chart");
            if (!container) return;
            let el = document.getElementById("yf-chart-toast");
            if (!el) {
                el = document.createElement("div");
                el.id = "yf-chart-toast";
                el.style.cssText = "position:absolute;top:10px;right:72px;z-index:30;padding:6px 11px;border-radius:8px;font-size:11px;font-family:ui-monospace,monospace;font-weight:700;pointer-events:none;transition:opacity 0.2s;";
                container.appendChild(el);
            }
            el.style.background = ok ? "rgba(0, 200, 5, 0.92)" : "rgba(239, 68, 68, 0.94)";
            el.style.color = ok ? "#000000" : "#ffffff";
            el.innerText = msg;
            el.style.opacity = "1";
            if (toastGraficoTimer) clearTimeout(toastGraficoTimer);
            toastGraficoTimer = setTimeout(() => { el.style.opacity = "0"; }, 3200);
        }

        async function executarAlterarOrdemGrafico({ ordem, alvoTipo, preco }) {
            const tickets = Array.isArray(ordem && ordem.tickets) ? ordem.tickets : [];
            if (!tickets.length) return;
            const sym = ordem.ativo || ativoSelecionado;
            if (alvoTipo === "PENDENTE") {
                const tk = tickets[0];
                const vol = Number(ordem.lote) || 0.01;
                const lado = String(ordem.lado || "COMPRA").toUpperCase();
                try {
                    const rCanc = await fetch(`${API_URL}/api/mt5/manual/cancelar`, {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ ativo: sym, ticket: tk }),
                    });
                    const dCanc = await rCanc.json().catch(() => ({}));
                    if (!rCanc.ok || !dCanc.ok) {
                        throw new Error(dCanc.detail || dCanc.erro || `HTTP ${rCanc.status}`);
                    }
                    const rOrd = await fetch(`${API_URL}/api/mt5/manual/ordem`, {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ ativo: sym, lado, modo: "PENDENTE", volume: vol, preco }),
                    });
                    const dOrd = await rOrd.json().catch(() => ({}));
                    if (!rOrd.ok || !dOrd.ok) {
                        throw new Error(dOrd.detail || dOrd.erro || `HTTP ${rOrd.status}`);
                    }
                    const msg = `Pendente ${sym} → ${formatarPreco(preco, sym)}`;
                    mostrarToastGrafico(`✓ ${msg}`, true);
                    adicionarLog("MT5", `${msg} [arraste no gráfico]`);
                    await atualizarGainsAtivos();
                    atualizarLinhasOrdensGrafico(true);
                } catch (e) {
                    mostrarToastGrafico(`⚠ ${e.message || "Falha ao mover pendente"}`, false);
                    adicionarLog("ERRO", `arraste PENDENTE ${sym}: ${e.message}`);
                }
                return;
            }
            const campo = alvoTipo === "SL" ? "sl" : "tp";
            mostrarToastGrafico(`⏳ Aplicando ${alvoTipo} ${sym} → ${formatarPreco(preco, sym)}...`, true);
            let okCount = 0;
            let ultimoErro = "";
            await Promise.all(tickets.map(async (tk) => {
                try {
                    const resp = await fetch(`${API_URL}/api/mt5/posicao/sltp`, {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ ticket: tk, ativo: sym, [campo]: preco }),
                    });
                    const dados = await resp.json().catch(() => ({}));
                    if (resp.ok && dados.ok) okCount++;
                    else ultimoErro = dados.detail || dados.erro || `HTTP ${resp.status}`;
                } catch (e) {
                    ultimoErro = e.message;
                }
            }));
            if (okCount > 0) {
                const msg = `${alvoTipo} ${sym} → ${formatarPreco(preco, sym)}${tickets.length > 1 ? ` (${okCount}/${tickets.length} pernas)` : ""}`;
                mostrarToastGrafico(`✓ ${msg}`, true);
                adicionarLog("MT5", `${msg} [arraste no gráfico]`);
                await atualizarGainsAtivos();
                atualizarLinhasOrdensGrafico(true);
            } else {
                mostrarToastGrafico(`⚠ ${ultimoErro || "Falha ao alterar ordem"}`, false);
                adicionarLog("ERRO", `arraste ${alvoTipo} ${sym}: ${ultimoErro}`);
            }
        }

        async function executarFecharOrdemGrafico(ordem) {
            const sym = (ordem && ordem.ativo) || ativoSelecionado;
            if (ordem && ordem.simulada) {
                try {
                    const resp = await fetch(`${API_URL}/api/telemetria/posicao/fechar`, {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ ativo: sym }),
                    });
                    const dados = await resp.json().catch(() => ({}));
                    if (resp.ok && dados.ok) {
                        const msg = `Telemetria ${sym} encerrada`;
                        mostrarToastGrafico(`✓ ${msg}`, true);
                        adicionarLog("EXEC", `${msg} [botão X no gráfico]`);
                        await atualizarGainsAtivos();
                        atualizarLinhasOrdensGrafico(true);
                    } else {
                        const erro = dados.detail || dados.erro || `HTTP ${resp.status}`;
                        mostrarToastGrafico(`⚠ ${erro}`, false);
                        adicionarLog("ERRO", `fechar telemetria ${sym}: ${erro}`);
                    }
                } catch (e) {
                    mostrarToastGrafico(`⚠ ${e.message}`, false);
                    adicionarLog("ERRO", `fechar telemetria ${sym}: ${e.message}`);
                }
                return;
            }
            const tickets = Array.isArray(ordem && ordem.tickets) ? ordem.tickets : [];
            if (!tickets.length) return;
            if (ordem.tipo === "PENDENTE") {
                try {
                    const resp = await fetch(`${API_URL}/api/mt5/manual/cancelar`, {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ ativo: sym, ticket: tickets[0] }),
                    });
                    const dados = await resp.json().catch(() => ({}));
                    if (resp.ok && dados.ok) {
                        const msg = `Pendente ${sym} cancelada`;
                        mostrarToastGrafico(`✓ ${msg}`, true);
                        adicionarLog("MT5", `${msg} [botão X no gráfico]`);
                        await atualizarGainsAtivos();
                        atualizarLinhasOrdensGrafico(true);
                    } else {
                        mostrarToastGrafico(`⚠ ${dados.detail || dados.erro || `HTTP ${resp.status}`}`, false);
                    }
                } catch (e) {
                    mostrarToastGrafico(`⚠ ${e.message}`, false);
                }
                return;
            }
            // Se clicou no X de uma linha de STOP ou TP, remove apenas o SL/TP (enviando 0) sem fechar a posicao
            if (ordem.tipo === "SL" || ordem.tipo === "TP") {
                const campo = ordem.tipo === "SL" ? "sl" : "tp";
                let okCount = 0;
                let ultimoErro = "";
                for (const tk of tickets) {
                    try {
                        const resp = await fetch(`${API_URL}/api/mt5/posicao/sltp`, {
                            method: "POST",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify({ ticket: tk, ativo: sym, [campo]: 0 }),
                        });
                        const dados = await resp.json().catch(() => ({}));
                        if (resp.ok && dados.ok) okCount++;
                        else ultimoErro = dados.detail || dados.erro || `HTTP ${resp.status}`;
                    } catch (e) {
                        ultimoErro = e.message;
                    }
                }
                if (okCount > 0) {
                    const msg = `${ordem.tipo} removido em ${sym}`;
                    mostrarToastGrafico(`✓ ${msg}`, true);
                    adicionarLog("MT5", `${msg} [botão X no gráfico]`);
                    await atualizarGainsAtivos();
                    atualizarLinhasOrdensGrafico(true);
                } else {
                    mostrarToastGrafico(`⚠ ${ultimoErro || "Falha ao remover SL/TP"}`, false);
                }
                return;
            }
            let okCount = 0;
            let ultimoErro = "";
            for (const tk of tickets) {
                try {
                    const resp = await fetch(`${API_URL}/api/mt5/posicao/fechar`, {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ ticket: tk, ativo: sym }),
                    });
                    const dados = await resp.json().catch(() => ({}));
                    if (resp.ok && dados.ok) okCount++;
                    else ultimoErro = dados.detail || dados.erro || `HTTP ${resp.status}`;
                } catch (e) {
                    ultimoErro = e.message;
                }
            }
            if (okCount > 0) {
                const msg = `${sym} encerrada (${okCount}/${tickets.length} posição${tickets.length > 1 ? "ões" : ""})`;
                mostrarToastGrafico(`✓ ${msg}`, true);
                adicionarLog("MT5", `${msg} [botão X no gráfico]`);
                await atualizarGainsAtivos();
                atualizarLinhasOrdensGrafico(true);
            } else {
                mostrarToastGrafico(`⚠ ${ultimoErro || "Falha ao fechar posição"}`, false);
                adicionarLog("ERRO", `fechar ${sym}: ${ultimoErro}`);
            }
        }

        if (window.EstudosChart && window.EstudosChart.configurarAcoesOrdens) {
            window.EstudosChart.configurarAcoesOrdens({
                onAlterarOrdem: executarAlterarOrdemGrafico,
                onFecharOrdem: executarFecharOrdemGrafico,
            });
        }

        function textoMarcaDagua() {
            const sym = String(ativoSelecionado || "").toUpperCase();
            if (!sym) return "";
            if (tipoGraficoSelecionado === "renko") {
                const brick = brickSizeDoAtivo(sym);
                const pf = precisaoDoAtivo(sym);
                const valFmt = String(Number(brick.toFixed(Math.max(pf.precision, 2))));
                return `${sym} · RENKO ${valFmt}`;
            }
            return `${sym} · ${timeframeSelecionado}`;
        }
        let ultimoTextoMarcaDagua = "";
        function atualizarMarcaDagua() {
            if (!graficoPrincipal) return;
            const txt = textoMarcaDagua();
            if (txt === ultimoTextoMarcaDagua) return;
            ultimoTextoMarcaDagua = txt;
            graficoPrincipal.applyOptions({
                watermark: {
                    visible: Boolean(txt),
                    fontSize: 48,
                    fontStyle: "bold",
                    horzAlign: "center",
                    vertAlign: "center",
                    color: "rgba(255, 255, 255, 0.06)",
                    text: txt,
                },
            });
        }
        function garantirGrafico() {
            const container = document.getElementById("yf-chart");
            if (!container || typeof LightweightCharts === "undefined") return null;
            if (!graficoPrincipal) {
                graficoPrincipal = LightweightCharts.createChart(container, {
                    autoSize: true,
                    layout: {
                        background: { color: "#121212" },
                        textColor: "#9aa0a6",
                        fontSize: 11,
                        attributionLogo: false,
                    },
                    watermark: {
                        visible: true,
                        fontSize: 48,
                        fontStyle: "bold",
                        horzAlign: "center",
                        vertAlign: "center",
                        color: "rgba(255, 255, 255, 0.06)",
                        text: textoMarcaDagua(),
                    },
                    grid: {
                        vertLines: { visible: false },
                        horzLines: { visible: false },
                    },
                    // Escala de preco a direita, como nos graficos de mercado.
                    rightPriceScale: { borderColor: "#2a2a2a", scaleMargins: { top: 0.08, bottom: 0.08 } },
                    timeScale: { borderColor: "#2a2a2a", timeVisible: true, secondsVisible: false, rightOffset: 6 },
                    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
                    handleScroll: true,
                    handleScale: true,
                });
                if (window.EstudosChart) {
                    window.EstudosChart.vincular(
                        graficoPrincipal,
                        container,
                        () => serieGrafico,
                        () => {
                            const d = estado[ativoSelecionado] || {};
                            return {
                                ativo: ativoSelecionado,
                                tipo: tipoGraficoSelecionado,
                                timeframe: timeframeSelecionado,
                                point: Number(d.point) || 0,
                                precision: precisaoDoAtivo(ativoSelecionado).precision,
                                brick: brickSizeDoAtivo(ativoSelecionado),
                                lastPrice: Number(d.last) || 0,
                            };
                        }
                    );
                }
                try {
                    graficoPrincipal.timeScale().subscribeVisibleLogicalRangeChange(() => {
                        if (macdGraficoAtivo) agendarAtualizacaoMacdGrafico();
                    });
                    graficoPrincipal.timeScale().subscribeSizeChange(() => {
                        if (macdGraficoAtivo) agendarAtualizacaoMacdGrafico();
                    });
                } catch (e) {}
            }
            return graficoPrincipal;
        }

        function agendarAtualizacaoGrafico() {
            if (rafGraficoPendente) return;
            rafGraficoPendente = true;
            requestAnimationFrame(() => {
                rafGraficoPendente = false;
                desenharGraficoPrincipal(false);
                atualizarMacdNoGrafico();
            });
        }

        // ---------- Multi-grafico: varios graficos na tela principal ----------
        const MULTI_GRAFICO_STORAGE_KEY = "b3_multi_grafico_v1";
        let multiGraficoAtivo = false;
        let multiAtivos = ["", "", ""];
        let multiPaineis = [];
        let painelSelecionado = -1; // -1 = grafico principal; 0..2 = painel extra
        let rafMultiPendente = false;
        let multiLarguraPct = 33;
        try {
            const larguraSalva = parseFloat(localStorage.getItem("b3_multi_largura_v1") || "");
            if (isFinite(larguraSalva) && larguraSalva >= 20 && larguraSalva <= 70) multiLarguraPct = larguraSalva;
        } catch (e) {}
        function aplicarLarguraMulti(notificar = true) {
            document.documentElement.style.setProperty("--multi-col-pct", `${multiLarguraPct}%`);
            const range = document.getElementById("multi-largura");
            const rotulo = document.getElementById("multi-largura-valor");
            if (range && Number(range.value) !== multiLarguraPct) range.value = String(multiLarguraPct);
            if (rotulo) rotulo.innerText = `${Math.round(multiLarguraPct)}%`;
            if (notificar) notificarResizeGrafico();
        }
        function definirLarguraMulti(valor) {
            const n = Number(valor);
            if (!isFinite(n)) return;
            multiLarguraPct = Math.max(20, Math.min(70, Math.round(n)));
            try { localStorage.setItem("b3_multi_largura_v1", String(multiLarguraPct)); } catch (e) {}
            aplicarLarguraMulti();
        }
        function larguraMultiIgual() {
            const body = document.querySelector(".yf-chart-body");
            const toolbar = document.getElementById("yf-studies-toolbar");
            if (!body || !toolbar) { definirLarguraMulti(50); return; }
            const larguraBody = body.clientWidth;
            const larguraBarra = toolbar.getBoundingClientRect().width;
            const espacos = 16; // dois gaps de 8px (barra->principal e principal->extras)
            if (!(larguraBody > 0)) { definirLarguraMulti(50); return; }
            const pct = ((larguraBody - larguraBarra - espacos) / 2 / larguraBody) * 100;
            definirLarguraMulti(Math.max(20, Math.min(70, Math.round(pct))));
        }
        try {
            const salvoMulti = JSON.parse(localStorage.getItem(MULTI_GRAFICO_STORAGE_KEY) || "{}");
            if (salvoMulti && typeof salvoMulti === "object") {
                multiGraficoAtivo = Boolean(salvoMulti.ativo);
                if (Array.isArray(salvoMulti.ativos)) {
                    multiAtivos = [0, 1, 2].map((i) => String(salvoMulti.ativos[i] || "").trim().toUpperCase());
                }
            }
        } catch (e) {}

        function salvarMultiPrefs() {
            try {
                localStorage.setItem(MULTI_GRAFICO_STORAGE_KEY, JSON.stringify({ ativo: multiGraficoAtivo, ativos: multiAtivos }));
            } catch (e) {}
        }
        function atualizarBotaoMultiGrafico() {
            const btn = document.getElementById("btn-multi-grafico");
            if (!btn) return;
            const controles = document.getElementById("multi-controles");
            if (controles) {
                controles.classList.toggle("hidden", !multiGraficoAtivo);
                controles.classList.toggle("inline-flex", multiGraficoAtivo);
            }
            btn.innerText = "⊞";
            btn.title = multiGraficoAtivo ? "Multi-gráfico ligado (clique para desligar)" : "Ligar multi-gráfico (até 4 gráficos ao mesmo tempo)";
            btn.className = multiGraficoAtivo
                ? "px-2 py-1 text-[11px] font-semibold rounded bg-[#00c805]/20 text-[#00c805] hover:opacity-90 cursor-pointer"
                : "px-2 py-1 text-[11px] font-semibold rounded bg-[#2a2a2a] text-slate-100 hover:bg-[#3a3a3a] cursor-pointer";
        }
        function candidatosExtras() {
            return ativosConhecidos.filter((a) => !ATIVOS_OCULTOS.has(a));
        }
        function quantidadeExtrasVisiveis() {
            const total = candidatosExtras().length;
            return Math.max(1, Math.min(3, total - 1));
        }
        function preencherExtrasPadrao() {
            const lista = candidatosExtras();
            const qtd = quantidadeExtrasVisiveis();
            const outros = lista.filter((a) => a !== ativoSelecionado);
            const pool = outros.length ? outros : lista;
            for (let i = 0; i < 3; i++) {
                if (i >= qtd) continue;
                const atual = multiAtivos[i];
                if (!atual || !lista.includes(atual) || atual === ativoSelecionado) {
                    multiAtivos[i] = pool[i % Math.max(1, pool.length)] || "";
                }
            }
        }
        function alternarMultiGrafico() {
            multiGraficoAtivo = !multiGraficoAtivo;
            if (multiGraficoAtivo) preencherExtrasPadrao();
            salvarMultiPrefs();
            aplicarMultiGrafico();
        }
        function aplicarMultiGrafico() {
            document.body.classList.toggle("multi-grafico-ativo", multiGraficoAtivo);
            if (!multiGraficoAtivo) painelSelecionado = -1;
            atualizarBotaoMultiGrafico();
            aplicarLarguraMulti(false);
            renderizarMultiPaineis();
            atualizarSelecaoPaineis();
            atualizarIndicadorPainel();
            renderizarTimeframes();
            renderizarTiposGrafico();
            notificarResizeGrafico();
        }
        function atualizarOpcoesSelectsExtras() {
            const lista = candidatosExtras();
            multiPaineis.forEach((p, i) => {
                if (!p.sel) return;
                const atual = multiAtivos[i] || "";
                const assinatura = lista.join(",") + "|" + atual;
                if (p.sel.dataset.assinatura === assinatura) return;
                p.sel.dataset.assinatura = assinatura;
                p.sel.innerHTML = "";
                const vazio = document.createElement("option");
                vazio.value = "";
                vazio.textContent = "(nenhum)";
                p.sel.appendChild(vazio);
                lista.forEach((a) => {
                    const o = document.createElement("option");
                    o.value = a;
                    o.textContent = a;
                    p.sel.appendChild(o);
                });
                if (atual && !lista.includes(atual)) {
                    const o = document.createElement("option");
                    o.value = atual;
                    o.textContent = atual;
                    p.sel.appendChild(o);
                }
                p.sel.value = atual;
            });
        }
        function renderizarMultiPaineis() {
            const col = document.getElementById("yf-multi-col");
            if (!col) return;
            multiPaineis.forEach((p) => { try { if (p.chart) p.chart.remove(); } catch (e) {} });
            multiPaineis = [];
            if (!multiGraficoAtivo) {
                col.classList.add("hidden");
                col.classList.remove("flex");
                col.innerHTML = "";
                document.documentElement.style.removeProperty("--multi-area-min");
                return;
            }
            col.classList.remove("hidden");
            col.classList.add("flex");
            col.innerHTML = "";
            const qtdExtras = quantidadeExtrasVisiveis();
            // Altura minima da area do grafico conforme o numero de paineis extras (cada extra com pelo menos ~84px).
            document.documentElement.style.setProperty("--multi-area-min", ({ 1: "300px", 2: "330px", 3: "372px" }[qtdExtras] || "320px"));
            for (let i = 0; i < qtdExtras; i++) {
                const card = document.createElement("div");
                card.className = "yf-card p-1.5 flex-1 min-h-0 flex flex-col yf-extra-painel";
                const head = document.createElement("div");
                head.className = "flex items-center justify-between gap-1 mb-1 shrink-0";
                const sel = document.createElement("select");
                sel.className = "bg-[#121212] text-white font-bold border border-[#333] rounded px-1 py-0.5 text-[11px] cursor-pointer focus:outline-none min-w-0 max-w-[55%]";
                sel.title = "Escolha o ativo deste painel";
                const direita = document.createElement("span");
                direita.className = "flex items-center gap-1 shrink-0";
                const preco = document.createElement("span");
                preco.className = "text-[11px] font-mono font-semibold text-slate-100 whitespace-nowrap";
                preco.innerText = "--";
                const btnMax = document.createElement("button");
                btnMax.type = "button";
                btnMax.className = "px-1.5 py-0.5 rounded bg-[#2a2a2a] text-[10px] text-slate-200 hover:bg-[#3a3a3a] cursor-pointer";
                btnMax.innerText = "⤢";
                btnMax.title = "Abrir este ativo no gráfico principal";
                btnMax.onclick = (ev) => { ev.stopPropagation(); if (multiAtivos[i]) selecionarAtivo(multiAtivos[i]); };
                direita.appendChild(preco);
                direita.appendChild(btnMax);
                head.appendChild(sel);
                head.appendChild(direita);
                const box = document.createElement("div");
                box.className = "yf-multi-canvas flex-1 min-h-0";
                box.title = "Duplo clique: abrir este ativo no grafico principal";
                card.appendChild(head);
                card.appendChild(box);
                col.appendChild(card);
                const painel = {
                    chart: null, serie: null, chave: null, box, sel, preco, card,
                    ultimoTempo: 0,
                    timeframe: timeframeSelecionado,
                    tipo: tipoGraficoSelecionado,
                    estadoRenko: null,
                    renkoAssinatura: "",
                };
                multiPaineis.push(painel);
                card.addEventListener("pointerdown", () => selecionarPainel(i));
                sel.onchange = () => {
                    multiAtivos[i] = sel.value || "";
                    salvarMultiPrefs();
                    if (painel.serie && painel.chart) { try { painel.chart.removeSeries(painel.serie); } catch (e) {} }
                    painel.serie = null;
                    painel.chave = null;
                    painel.estadoRenko = null;
                    selecionarPainel(i);
                    desenharExtra(i, true);
                    atualizarIndicadorPainel();
                };
                box.addEventListener("dblclick", () => {
                    if (multiAtivos[i]) selecionarAtivo(multiAtivos[i]);
                });
            }
            if (painelSelecionado >= qtdExtras) painelSelecionado = -1;
            atualizarOpcoesSelectsExtras();
            multiPaineis.forEach((p, i) => {
                if (multiAtivos[i]) garantirGraficoExtra(p);
            });
            setTimeout(() => multiPaineis.forEach((_, i) => desenharExtra(i, true)), 20);
            atualizarIndicadorPainel();
        }
        function garantirGraficoExtra(p) {
            if (!p || !p.box || typeof LightweightCharts === "undefined") return null;
            if (!p.chart) {
                p.chart = LightweightCharts.createChart(p.box, {
                    autoSize: true,
                    layout: { background: { color: "#121212" }, textColor: "#9aa0a6", fontSize: 10, attributionLogo: false },
                    grid: { vertLines: { visible: false }, horzLines: { visible: false } },
                    rightPriceScale: { borderColor: "#2a2a2a", scaleMargins: { top: 0.08, bottom: 0.08 } },
                    timeScale: { borderColor: "#2a2a2a", timeVisible: true, secondsVisible: false, rightOffset: 4 },
                    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
                    handleScroll: true,
                    handleScale: true,
                });
            }
            return p.chart;
        }
        function atualizarRenkoDoPainel(p, precoVivo, brick) {
            const st = p.estadoRenko;
            if (!st || !(brick > 0) || !isFinite(precoVivo) || precoVivo <= 0) return;
            const novos = [];
            let guarda = 0;
            while (precoVivo - st.base >= brick - 1e-12 && guarda < 50) {
                const open = st.base;
                const close = st.base + brick;
                const tijolo = { time: st.tempoAberto, open, high: close, low: open, close };
                st.fechados.push(tijolo);
                novos.push(tijolo);
                st.base = close;
                st.tempoAberto += 60;
                guarda++;
            }
            guarda = 0;
            while (st.base - precoVivo >= brick - 1e-12 && guarda < 50) {
                const open = st.base;
                const close = st.base - brick;
                const tijolo = { time: st.tempoAberto, open, high: open, low: close, close };
                st.fechados.push(tijolo);
                novos.push(tijolo);
                st.base = close;
                st.tempoAberto += 60;
                guarda++;
            }
            if (st.fechados.length > 1500) st.fechados.splice(0, st.fechados.length - 1500);
            const aberto = {
                time: st.tempoAberto,
                open: st.base,
                high: Math.max(st.base, precoVivo),
                low: Math.min(st.base, precoVivo),
                close: precoVivo,
            };
            try {
                novos.forEach((t) => p.serie.update(t));
                p.serie.update(aberto);
            } catch (e) {
                p.serie.setData([...st.fechados, aberto]);
            }
        }
        function desenharExtra(indice, forcarRecriar = false) {
            const p = multiPaineis[indice];
            if (!p) return;
            const ativo = multiAtivos[indice] || "";
            const d = ativo ? (estado[ativo] || {}) : {};
            p.preco.innerText = ativo && isFinite(Number(d.last)) ? formatarPreco(Number(d.last)) : "--";
            if (!ativo) {
                if (p.serie && p.chart) { try { p.chart.removeSeries(p.serie); } catch (e) {} }
                p.serie = null;
                p.chave = null;
                p.estadoRenko = null;
                return;
            }
            const chart = garantirGraficoExtra(p);
            if (!chart) return;
            const histAtivo = historico[ativo] || {};
            const velas1m = histAtivo.velas1m || [];
            const pf = precisaoDoAtivo(ativo);
            const priceFormat = { type: "price", precision: pf.precision, minMove: pf.minMove };
            const tf = p.timeframe || "1m";
            const tipo = p.tipo || "renko";
            const brick = tipo === "renko" ? brickSizeDoAtivo(ativo) : null;
            const chave = tipo === "renko"
                ? `${ativo}|renko|${brick}|${pf.precision}`
                : `${ativo}|${tipo}|${tf}|${pf.precision}`;
            const precisaRecriar = forcarRecriar || chave !== p.chave || !p.serie;
            if (precisaRecriar) {
                if (p.serie) { try { chart.removeSeries(p.serie); } catch (e) {} p.serie = null; }
                if (tipo === "candle" || tipo === "renko") {
                    p.serie = chart.addCandlestickSeries({
                        upColor: "#00c805", downColor: "#ff3b30",
                        borderVisible: false, wickVisible: true,
                        wickUpColor: "#00c805", wickDownColor: "#ff3b30",
                        priceFormat,
                    });
                } else {
                    p.serie = chart.addAreaSeries({
                        lineColor: "#00c805",
                        topColor: "rgba(0,200,5,0.25)",
                        bottomColor: "rgba(0,0,0,0)",
                        lineWidth: 2,
                        priceFormat,
                    });
                }
                p.chave = chave;
                p.ultimoTempo = 0;
                p.estadoRenko = null;
                p.renkoAssinatura = "";
            }
            if (tipo === "renko") {
                if (velas1m.length < 2) {
                    try { p.serie.setData([]); } catch (e) {}
                    return;
                }
                const assinatura = `${velas1m.length}|${velas1m[velas1m.length - 1].time}|${brick}`;
                if (precisaRecriar || !p.estadoRenko || p.renkoAssinatura !== assinatura) {
                    const st = construirEstadoRenko(ativo, velas1m, brick, false);
                    p.estadoRenko = st;
                    p.renkoAssinatura = assinatura;
                    if (!st) { try { p.serie.setData([]); } catch (e) {} return; }
                    const precoVivo = Number(d.last) || Number(velas1m[velas1m.length - 1].close);
                    const aberto = {
                        time: st.tempoAberto,
                        open: st.base,
                        high: Math.max(st.base, precoVivo),
                        low: Math.min(st.base, precoVivo),
                        close: precoVivo,
                    };
                    p.serie.setData([...st.fechados, aberto]);
                    chart.timeScale().fitContent();
                    return;
                }
                const precoVivo = Number(d.last) || Number(velas1m[velas1m.length - 1].close);
                atualizarRenkoDoPainel(p, precoVivo, brick);
                return;
            }
            let pontos = [];
            let pontosCandle = [];
            if (velas1m.length >= 2) {
                const segundos = TF_SEGUNDOS[tf] || 60;
                const velas = agregarVelas(velas1m, segundos);
                if (tipo === "candle") {
                    pontosCandle = velas;
                } else {
                    pontos = velas.map((v) => ({ time: v.time, value: v.close }));
                }
            } else {
                const precos = histAtivo.precos || [];
                const tempos = histAtivo.tempos || [];
                let ultT = 0;
                for (let k = 0; k < precos.length; k++) {
                    let tDisp = paraTempoGrafico(tempos[k] || 0);
                    if (tDisp <= ultT) tDisp = ultT + 1;
                    ultT = tDisp;
                    if (tipo === "candle") {
                        pontosCandle.push({ time: tDisp, open: precos[k], high: precos[k], low: precos[k], close: precos[k] });
                    } else {
                        pontos.push({ time: tDisp, value: precos[k] });
                    }
                }
            }
            const dados = tipo === "candle" ? pontosCandle : pontos;
            if (!dados.length) return;
            const ultimo = dados[dados.length - 1];
            if (precisaRecriar || p.ultimoTempo === 0 || ultimo.time < p.ultimoTempo) {
                p.serie.setData(dados);
                p.ultimoTempo = ultimo.time;
                if (precisaRecriar) chart.timeScale().fitContent();
            } else {
                try {
                    p.serie.update(ultimo);
                    p.ultimoTempo = ultimo.time;
                } catch (e) {
                    p.serie.setData(dados);
                    p.ultimoTempo = ultimo.time;
                }
            }
        }
        function desenharTodosExtras(forcarRecriar = false) {
            if (!multiGraficoAtivo) return;
            multiPaineis.forEach((_, i) => { try { desenharExtra(i, forcarRecriar); } catch (e) {} });
        }
        function agendarAtualizacaoExtras(ativo = null) {
            if (!multiGraficoAtivo) return;
            if (ativo && !multiAtivos.slice(0, multiPaineis.length).includes(ativo)) return;
            if (rafMultiPendente) return;
            rafMultiPendente = true;
            requestAnimationFrame(() => {
                rafMultiPendente = false;
                desenharTodosExtras(false);
            });
        }
        function sincronizarMultiAposAtivos() {
            if (!multiGraficoAtivo) return;
            if (multiPaineis.length !== quantidadeExtrasVisiveis()) {
                preencherExtrasPadrao();
                salvarMultiPrefs();
                renderizarMultiPaineis();
            } else {
                atualizarOpcoesSelectsExtras();
                desenharTodosExtras(true);
            }
        }
        function iniciarMultiGrafico() {
            atualizarOpcoesSelectsExtras();
            aplicarMultiGrafico();
        }

        function construirEstadoRenko(ativo, velas1m, brick, guardarEstado = true) {
            const fechados = [];
            if (!velas1m.length || !(brick > 0)) return null;
            const p0 = Number(velas1m[0].open ?? velas1m[0].close);
            if (!isFinite(p0) || p0 <= 0) return null;
            let base = Math.round(p0 / brick) * brick;
            let ultimoTempo = 0;

            const empurrarPreco = (p, tUtc) => {
                if (!isFinite(p)) return;
                let tDisp = paraTempoGrafico(Number(tUtc) || 0);
                let guarda = 0;
                while (p - base >= brick - 1e-12 && guarda < 400) {
                    const open = base;
                    const close = base + brick;
                    if (tDisp <= ultimoTempo) tDisp = ultimoTempo + 1;
                    fechados.push({ time: tDisp, open, high: close, low: open, close });
                    ultimoTempo = tDisp;
                    base = close;
                    guarda++;
                }
                guarda = 0;
                while (base - p >= brick - 1e-12 && guarda < 400) {
                    const open = base;
                    const close = base - brick;
                    if (tDisp <= ultimoTempo) tDisp = ultimoTempo + 1;
                    fechados.push({ time: tDisp, open, high: open, low: close, close });
                    ultimoTempo = tDisp;
                    base = close;
                    guarda++;
                }
            };

            // Usa velas M1 fechadas para construir o historico de tijolos de forma deterministica.
            const limite = Math.max(1, velas1m.length - 1);
            for (let i = 0; i < limite; i++) {
                const v = velas1m[i];
                if (v.close >= v.open) {
                    empurrarPreco(v.low, v.time);
                    empurrarPreco(v.high, v.time);
                } else {
                    empurrarPreco(v.high, v.time);
                    empurrarPreco(v.low, v.time);
                }
                empurrarPreco(v.close, v.time);
            }
            const ultimaVela = velas1m[velas1m.length - 1];
            const precoVivo = Number((estado[ativo] || {}).last) || Number(ultimaVela.close);
            empurrarPreco(precoVivo, ultimaVela.time);

            const tUltimo = ultimoTempo || paraTempoGrafico(ultimaVela.time);
            const st = {
                brick,
                base,
                fechados: fechados.slice(-1500),
                tempoAberto: tUltimo + 60,
                ultimoFechadoCount: fechados.length,
                plotado: false,
            };
            if (guardarEstado) estadoRenko[ativo] = st;
            return st;
        }

        function atualizarRenkoIncremental(ativo, precoVivo, brick) {
            const st = estadoRenko[ativo];
            if (!st || st.brick !== brick || !isFinite(precoVivo) || precoVivo <= 0) return null;
            const novos = [];
            let guarda = 0;
            while (precoVivo - st.base >= brick - 1e-12 && guarda < 50) {
                const open = st.base;
                const close = st.base + brick;
                const tijolo = { time: st.tempoAberto, open, high: close, low: open, close };
                st.fechados.push(tijolo);
                novos.push(tijolo);
                st.base = close;
                st.tempoAberto += 60;
                guarda++;
            }
            guarda = 0;
            while (st.base - precoVivo >= brick - 1e-12 && guarda < 50) {
                const open = st.base;
                const close = st.base - brick;
                const tijolo = { time: st.tempoAberto, open, high: open, low: close, close };
                st.fechados.push(tijolo);
                novos.push(tijolo);
                st.base = close;
                st.tempoAberto += 60;
                guarda++;
            }
            if (st.fechados.length > 1500) st.fechados.splice(0, st.fechados.length - 1500);

            // Bloco em formacao com timestamp FIXO (tempoAberto): nunca pula no eixo X.
            const aberto = {
                time: st.tempoAberto,
                open: st.base,
                high: Math.max(st.base, precoVivo),
                low: Math.min(st.base, precoVivo),
                close: precoVivo,
            };
            return { st, novos, aberto };
        }

        const TF_SEGUNDOS = {"1m":60,"5m":300,"15m":900,"1h":3600,"4h":14400,"1D":86400,"1S":86400,"1M":86400,"3M":86400,"6M":86400,"YTD":86400,"1A":86400,"2A":86400,"5A":86400,"10A":86400,"TUDO":86400};
        function agregarVelas(velas, segundos) {
            const mapa = new Map();
            velas.forEach((v) => {
                const bucket = Math.floor(v.time / segundos) * segundos;
                if (!mapa.has(bucket)) {
                    mapa.set(bucket, { time: paraTempoGrafico(bucket), open: v.open, high: v.high, low: v.low, close: v.close });
                } else {
                    const b = mapa.get(bucket);
                    b.high = Math.max(b.high, v.high);
                    b.low = Math.min(b.low, v.low);
                    b.close = v.close;
                }
            });
            return Array.from(mapa.values()).sort((a, b) => a.time - b.time);
        }

        let pernasGraficoAtivo = true;
        let seriePernasGrafico = null;

        function alternarPernasGrafico() {
            pernasGraficoAtivo = !pernasGraficoAtivo;
            const btn = document.getElementById("btn-pernas-grafico");
            if (btn) {
                btn.innerText = pernasGraficoAtivo ? "Pernas: ON" : "Pernas: OFF";
                btn.className = pernasGraficoAtivo
                    ? "px-2 py-1 text-[11px] font-semibold rounded bg-sky-500/20 text-sky-300 hover:opacity-90 cursor-pointer"
                    : "px-2 py-1 text-[11px] font-semibold rounded bg-[#2a2a2a] text-[#9aa0a6] hover:bg-[#3a3a3a] cursor-pointer";
            }
            desenharGraficoPrincipal(true);
        }

        function calcularZigZagPivots(barras, brick, reversaoBricks = 8.0) {
            if (!Array.isArray(barras) || barras.length < 5 || !isFinite(brick) || brick <= 0) {
                return { pontos: [], markers: [], direcao: "NEUTRO" };
            }
            const limiar = brick * Math.max(2.0, reversaoBricks);
            const pivos = [];
            let extAlto = Number(barras[0].high ?? barras[0].close ?? barras[0].value);
            let extBaixo = Number(barras[0].low ?? barras[0].close ?? barras[0].value);
            let tAlto = barras[0].time;
            let tBaixo = barras[0].time;
            let dir = null;

            for (let i = 1; i < barras.length; i++) {
                const b = barras[i];
                const hi = Number(b.high ?? b.close ?? b.value);
                const lo = Number(b.low ?? b.close ?? b.value);
                if (!isFinite(hi) || !isFinite(lo)) continue;
                if (dir === null) {
                    if (hi > extAlto) { extAlto = hi; tAlto = b.time; }
                    if (lo < extBaixo) { extBaixo = lo; tBaixo = b.time; }
                    if (hi - extBaixo >= limiar && lo >= extBaixo) {
                        pivos.push({ tipo: "FUNDO", time: tBaixo, value: extBaixo });
                        dir = "ALTA"; extAlto = hi; tAlto = b.time;
                    } else if (extAlto - lo >= limiar && hi <= extAlto) {
                        pivos.push({ tipo: "TOPO", time: tAlto, value: extAlto });
                        dir = "BAIXA"; extBaixo = lo; tBaixo = b.time;
                    }
                    continue;
                }
                if (dir === "ALTA") {
                    if (hi > extAlto) { extAlto = hi; tAlto = b.time; }
                    else if (extAlto - lo >= limiar) {
                        pivos.push({ tipo: "TOPO", time: tAlto, value: extAlto });
                        dir = "BAIXA"; extBaixo = lo; tBaixo = b.time;
                    }
                } else {
                    if (lo < extBaixo) { extBaixo = lo; tBaixo = b.time; }
                    else if (hi - extBaixo >= limiar) {
                        pivos.push({ tipo: "FUNDO", time: tBaixo, value: extBaixo });
                        dir = "ALTA"; extAlto = hi; tAlto = b.time;
                    }
                }
            }

            const ult = barras[barras.length - 1];
            const pxRef = Number(ult.close ?? ult.value ?? ult.high ?? 0);
            const topos = pivos.filter((p) => p.tipo === "TOPO");
            const fundos = pivos.filter((p) => p.tipo === "FUNDO");
            const uTopo = topos.length ? topos[topos.length - 1].value : null;
            const aTopo = topos.length >= 2 ? topos[topos.length - 2].value : null;
            const uFundo = fundos.length ? fundos[fundos.length - 1].value : null;
            const aFundo = fundos.length >= 2 ? fundos[fundos.length - 2].value : null;

            let direcao = "NEUTRO";
            if (dir === "BAIXA") {
                if ((uFundo !== null && pxRef < uFundo) || (uTopo !== null && aTopo !== null && uTopo < aTopo)) direcao = "BAIXA";
            } else if (dir === "ALTA") {
                if ((uTopo !== null && pxRef > uTopo) || (uFundo !== null && aFundo !== null && uFundo > aFundo)) direcao = "ALTA";
            }

            // Dedup timestamps estritamente crescentes e adiciona ponto vivo atual
            const pontos = [];
            const markers = [];
            let ultT = -1;
            pivos.forEach((pv) => {
                if (pv.time > ultT) {
                    pontos.push({ time: pv.time, value: pv.value });
                    markers.push({
                        time: pv.time,
                        position: pv.tipo === "TOPO" ? "aboveBar" : "belowBar",
                        color: "#38bdf8",
                        shape: "circle",
                        size: 0.7,
                    });
                    ultT = pv.time;
                }
            });
            if (ult.time > ultT && pxRef > 0) {
                pontos.push({ time: ult.time, value: pxRef });
            }
            return { pontos, markers, direcao };
        }

        function atualizarPernasNoGrafico(chart, barras, brick) {
            const badge = document.getElementById("macro-tendencia-badge");
            if (!chart || !pernasGraficoAtivo || !Array.isArray(barras) || barras.length < 5) {
                if (seriePernasGrafico && chart) {
                    try { chart.removeSeries(seriePernasGrafico); } catch (e) {}
                }
                seriePernasGrafico = null;
                if (badge) badge.classList.add("hidden");
                return;
            }
            const res = calcularZigZagPivots(barras, brick, 8.0);
            if (res.pontos.length < 2) {
                if (seriePernasGrafico) {
                    try { seriePernasGrafico.setData([]); } catch (e) {}
                }
                if (badge) badge.classList.add("hidden");
                return;
            }
            const corLinha = res.direcao === "ALTA" ? "#00e676" : (res.direcao === "BAIXA" ? "#ff3b30" : "#38bdf8");
            if (!seriePernasGrafico) {
                seriePernasGrafico = chart.addLineSeries({
                    color: corLinha,
                    lineWidth: 2,
                    priceLineVisible: false,
                    lastValueVisible: false,
                    crosshairMarkerVisible: false,
                });
            } else {
                seriePernasGrafico.applyOptions({ color: corLinha });
            }
            try {
                seriePernasGrafico.setData(res.pontos);
                seriePernasGrafico.setMarkers(res.markers);
            } catch (e) {}

            if (badge) {
                badge.classList.remove("hidden");
                if (res.direcao === "ALTA") {
                    badge.innerText = "Macro: ALTA (só COMPRA)";
                    badge.className = "text-[10px] font-mono font-bold px-1.5 py-0.5 rounded ml-1 bg-[#00c805]/20 text-[#00c805]";
                } else if (res.direcao === "BAIXA") {
                    badge.innerText = "Macro: BAIXA (só VENDA)";
                    badge.className = "text-[10px] font-mono font-bold px-1.5 py-0.5 rounded ml-1 bg-[#ff3b30]/20 text-[#ff3b30]";
                } else {
                    badge.innerText = "Macro: NEUTRO";
                    badge.className = "text-[10px] font-mono font-bold px-1.5 py-0.5 rounded ml-1 bg-sky-500/20 text-sky-300";
                }
            }
        }

        function desenharGraficoPrincipal(forcarRecriar = false) {
            const chart = garantirGrafico();
            if (!chart) return;
            if (macdGraficoAtivo) agendarAtualizacaoMacdGrafico();
            atualizarMarcaDagua();
            const historicoAtivo = historico[ativoSelecionado] || {};
            const velas1m = historicoAtivo.velas1m || [];
            const info = document.getElementById("view-info");
            const tipo = tipoGraficoSelecionado;
            const pf = precisaoDoAtivo(ativoSelecionado);
            const priceFormat = { type: "price", precision: pf.precision, minMove: pf.minMove };

            if (velas1m.length < 2) {
                const serieCompleta = historicoAtivo.precos || [];
                if (serieCompleta.length < 2) { if (info) info.innerText = "aguardando velas..."; return; }
                const temposRaw = (historicoAtivo.tempos && historicoAtivo.tempos.length === serieCompleta.length)
                    ? historicoAtivo.tempos : serieCompleta.map((_, i) => Math.floor(Date.now() / 1000) - serieCompleta.length + 1 + i);
                const chave = `${ativoSelecionado}|${tipo}|ticks|${pf.precision}`;
                const precisaRecriar = forcarRecriar || chave !== chaveSerieAtual || !serieGrafico;
                if (precisaRecriar) {
                    limparLinhasOrdensGrafico();
                    if (serieGrafico) { chart.removeSeries(serieGrafico); serieGrafico = null; }
                    if (tipo === "candle" || tipo === "renko") {
                        serieGrafico = chart.addCandlestickSeries({
                            upColor: "#00c805", downColor: "#ff3b30", borderVisible: false,
                            wickUpColor: "#00c805", wickDownColor: "#ff3b30", priceFormat,
                        });
                    } else {
                        serieGrafico = chart.addAreaSeries({
                            lineColor: "#00c805", topColor: "rgba(0,200,5,0.25)",
                            bottomColor: "rgba(0,0,0,0)", lineWidth: 2, priceFormat,
                        });
                    }
                    chaveSerieAtual = chave;
                    ultimoTempoSeriePlotado = 0;
                }
                if (tipo === "renko") {
                    const brick = brickSizeDoAtivo(ativoSelecionado);
                    const p0 = serieCompleta[0], pN = serieCompleta[serieCompleta.length - 1];
                    const tDisp = paraTempoGrafico(temposRaw[temposRaw.length - 1]);
                    serieGrafico.setData([{ time: tDisp, open: p0, high: Math.max(...serieCompleta), low: Math.min(...serieCompleta), close: pN }]);
                    if (precisaRecriar) chart.timeScale().fitContent();
                    if (info) info.innerText = `bloco ${brick} · aguardando velas M1 · renko`;
                    atualizarLinhasOrdensGrafico(precisaRecriar);
                    return;
                } else {
                    const pontos = [];
                    let ultT = 0;
                    for (let i = 0; i < serieCompleta.length; i++) {
                        let tDisp = paraTempoGrafico(temposRaw[i]);
                        if (tDisp <= ultT) tDisp = ultT + 1;
                        ultT = tDisp;
                        const p = serieCompleta[i];
                        pontos.push(tipo === "candle" ? { time: tDisp, open: p, high: p, low: p, close: p } : { time: tDisp, value: p });
                    }
                    serieGrafico.setData(pontos);
                }
                if (precisaRecriar) chart.timeScale().fitContent();
                if (info) info.innerText = `${serieCompleta.length} ticks · ${tipo}`;
                atualizarLinhasOrdensGrafico(precisaRecriar);
                if (window.EstudosChart) window.EstudosChart.notificarAtualizacao();
                return;
            }

            const segundos = TF_SEGUNDOS[timeframeSelecionado] || 60;
            const velas = agregarVelas(velas1m, segundos);
            if (!velas.length) { if (info) info.innerText = "sem dados"; return; }

            const brickAtual = tipo === "renko" ? brickSizeDoAtivo(ativoSelecionado) : null;
            const chave = tipo === "renko"
                ? `${ativoSelecionado}|renko|${brickAtual}|${pf.precision}`
                : `${ativoSelecionado}|${tipo}|${timeframeSelecionado}|${pf.precision}`;
            const precisaRecriar = forcarRecriar || chave !== chaveSerieAtual || !serieGrafico;

            if (precisaRecriar) {
                limparLinhasOrdensGrafico();
                if (seriePernasGrafico) { try { chart.removeSeries(seriePernasGrafico); } catch (e) {} seriePernasGrafico = null; }
                if (serieGrafico) { chart.removeSeries(serieGrafico); serieGrafico = null; }
                if (tipo === "candle" || tipo === "renko") {
                    serieGrafico = chart.addCandlestickSeries({
                        upColor: "#00c805", downColor: "#ff3b30",
                        borderVisible: false, wickVisible: true,
                        wickUpColor: "#00c805", wickDownColor: "#ff3b30",
                        priceFormat,
                    });
                } else {
                    serieGrafico = chart.addAreaSeries({
                        lineColor: "#00c805", topColor: "rgba(0,200,5,0.25)",
                        bottomColor: "rgba(0,0,0,0)", lineWidth: 2,
                        priceFormat,
                    });
                }
                chaveSerieAtual = chave;
                ultimoTempoSeriePlotado = 0;
            }

            if (tipo === "renko") {
                const brick = brickAtual;
                const precisaReconstruir = precisaRecriar || !estadoRenko[ativoSelecionado] || estadoRenko[ativoSelecionado].brick !== brick;
                if (precisaReconstruir) {
                    const st = construirEstadoRenko(ativoSelecionado, velas1m, brick);
                    if (!st) {
                        serieGrafico.setData(velas);
                        if (info) info.innerText = `bloco ${brick} · sem tijolos · renko`;
                        return;
                    }
                    const precoVivo = Number((estado[ativoSelecionado] || {}).last) || Number(velas1m[velas1m.length - 1].close);
                    const aberto = {
                        time: st.tempoAberto,
                        open: st.base,
                        high: Math.max(st.base, precoVivo),
                        low: Math.min(st.base, precoVivo),
                        close: precoVivo,
                    };
                    const todosRenko = [...st.fechados, aberto];
                    serieGrafico.setData(todosRenko);
                    st.plotado = true;
                    chart.timeScale().fitContent();
                    if (info) info.innerText = `${st.fechados.length} tijolos (bloco ${brick}) · renko`;
                    atualizarPernasNoGrafico(chart, todosRenko, brick);
                    atualizarLinhasOrdensGrafico(true);
                    if (window.EstudosChart) window.EstudosChart.notificarAtualizacao();
                    return;
                }

                // Atualizacao 100% incremental: bloco em formacao mantem timestamp fixo via update().
                const precoVivo = Number((estado[ativoSelecionado] || {}).last) || Number(velas1m[velas1m.length - 1].close);
                const res = atualizarRenkoIncremental(ativoSelecionado, precoVivo, brick);
                if (res) {
                    try {
                        res.novos.forEach((tij) => serieGrafico.update(tij));
                        serieGrafico.update(res.aberto);
                    } catch (e) {
                        serieGrafico.setData([...res.st.fechados, res.aberto]);
                    }
                    if (info) info.innerText = `${res.st.fechados.length} tijolos (bloco ${brick}) · renko`;
                    atualizarPernasNoGrafico(chart, [...res.st.fechados, res.aberto], brick);
                }
                atualizarLinhasOrdensGrafico(false);
                if (window.EstudosChart) window.EstudosChart.notificarAtualizacao();
                return;
            }

            // Candle e Linha: usa setData() so na carga/troca e update() incremental nos ticks!
            const ultima = velas[velas.length - 1];
            const pontoFinal = tipo === "candle" ? ultima : { time: ultima.time, value: ultima.close };
            if (precisaRecriar || ultimoTempoSeriePlotado === 0 || ultima.time < ultimoTempoSeriePlotado) {
                if (tipo === "candle") {
                    serieGrafico.setData(velas);
                } else {
                    serieGrafico.setData(velas.map((v) => ({ time: v.time, value: v.close })));
                }
                ultimoTempoSeriePlotado = ultima.time;
                if (precisaRecriar) chart.timeScale().fitContent();
            } else {
                try {
                    serieGrafico.update(pontoFinal);
                    ultimoTempoSeriePlotado = ultima.time;
                } catch (e) {
                    // Fallback seguro caso chegue vela fora de sequencia
                    if (tipo === "candle") serieGrafico.setData(velas);
                    else serieGrafico.setData(velas.map((v) => ({ time: v.time, value: v.close })));
                    ultimoTempoSeriePlotado = ultima.time;
                }
            }
            if (info) info.innerText = `${velas.length} velas · ${timeframeSelecionado} · ${tipo}`;
            atualizarLinhasOrdensGrafico(precisaRecriar);
            if (window.EstudosChart) window.EstudosChart.notificarAtualizacao();
        }

        function atualizarMetricas() {
            const d = estado[ativoSelecionado];
            const serie = (historico[ativoSelecionado] || {}).precos || [];
            const set = (id, v) => { const e = document.getElementById(id); if (e) e.innerText = v; };
            set("tele-ativo-titulo", ativoSelecionado || "--");
            const pxAtual = d && isFinite(Number(d.last)) ? formatarPreco(d.last) : "--";
            set("page-topbar-ativo", `${ativoSelecionado || "--"} · ${pxAtual}`);
            if (!serie.length) {
                ["m-abertura","m-alta","m-baixa","m-vol","m-delta","m-imb","m-max52","m-min52","m-volmed","m-pl","m-cap","m-beta"].forEach((id) => set(id, "--"));
                return;
            }
            set("m-abertura", formatarPreco(serie[0]));
            set("m-alta", formatarPreco(Math.max(...serie)));
            set("m-baixa", formatarPreco(Math.min(...serie)));
            set("m-vol", formatarNumero(serie.length));
            set("m-delta", d ? formatarNumero(Number(d.delta) || 0) : "--");
            set("m-imb", d ? (Number(d.imbalance) || 0).toFixed(2) : "--");
            set("m-max52", formatarPreco(Math.max(...serie)));
            set("m-min52", formatarPreco(Math.min(...serie)));
            set("m-volmed", d ? `${taxaDeTicks(ativoSelecionado).toFixed(1).replace(".", ",")} ticks/s` : "--");
            set("m-pl", "--");
            set("m-cap", "--");
            set("m-beta", "--");
            const canvasMacd = document.getElementById("macd-canvas");
            if (canvasMacd) desenharMacd(canvasMacd, (historico[ativoSelecionado] || {}).macd || []);
        }

        // ---------- Otimizacao Renko (dados coletados + ativo ao vivo) ----------
        let otimDados = null;
        let otimCarregando = false;
        let otimAtivoSel = null;
        let otimBrickVisivel = null;
        const otimRenkoVivo = {};
        let otimUltimoDesenho = 0;

        function otimItemAtivo(ativo) {
            if (!otimDados || !Array.isArray(otimDados.ativos)) return null;
            return otimDados.ativos.find((it) => it.ativo === ativo) || null;
        }
        function otimCasasBrick(ativo, valor) {
            const d = estado[ativo] || {};
            const pt = Number(d.point) || Number((otimItemAtivo(ativo) || {}).point) || 0;
            if (pt > 0 && pt < 1) return Math.max(0, Math.min(6, Math.round(-Math.log10(pt))));
            return pt === 0.01 ? 2 : casasDecimais(Number(valor) || 0, ativo);
        }
        function otimFmtBrick(valor, ativo) {
            const v = Number(valor);
            if (!isFinite(v) || v <= 0) return "--";
            const casas = otimCasasBrick(ativo, v);
            return v.toLocaleString("pt-BR", { minimumFractionDigits: casas, maximumFractionDigits: casas });
        }
        function otimDataHora(iso) {
            if (!iso) return "--";
            const d = new Date(iso);
            if (isNaN(d)) return "--";
            return d.toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
        }
        function otimPreviewBrickAtual() {
            if (otimBrickVisivel && isFinite(otimBrickVisivel) && otimBrickVisivel > 0) return Number(otimBrickVisivel);
            const it = otimItemAtivo(otimAtivoSel);
            if (!it) return 0;
            const sug = Number(it.brick_sugerido) || 0;
            if (sug > 0) return sug;
            const atual = Number(it.brick_atual) || 0;
            if (atual > 0) return atual;
            return Number(brickSizeRoboDoAtivo(otimAtivoSel)) || 0;
        }
        async function carregarOtimizacaoRenko(forcar = false) {
            if (otimCarregando) return;
            otimCarregando = true;
            const st = document.getElementById("otim-status");
            if (st) {
                st.innerText = forcar ? "Recalculando..." : "Carregando...";
                st.className = "text-xs font-bold px-2 py-1 rounded bg-amber-500/20 text-amber-300";
            }
            if (!otimDados) {
                const lista = document.getElementById("otim-lista");
                if (lista) lista.innerHTML = '<div class="text-[11px] text-[#9aa0a6]">Lendo os ticks coletados e simulando os bricks Renko...</div>';
                const corpo = document.getElementById("otim-candidatos");
                if (corpo) corpo.innerHTML = '<tr><td colspan="9" class="py-3 text-center text-[#9aa0a6]">Calculando otimização com os dados coletados...</td></tr>';
            }
            try {
                const resp = await fetch(`/api/otimizacao/renko${forcar ? "?refresh=1" : ""}`, { cache: "no-store" });
                if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                otimDados = await resp.json();
                const itens = Array.isArray(otimDados.ativos) ? otimDados.ativos : [];
                aplicarBlocosSugeridosRenko(itens);
                if (!otimAtivoSel || !itens.some((it) => it.ativo === otimAtivoSel)) {
                    const pref = itens.find((it) => it.ativo === ativoSelecionado && !it.sem_dados)
                        || itens.find((it) => !it.sem_dados)
                        || itens[0];
                    otimAtivoSel = pref ? pref.ativo : null;
                }
                otimBrickVisivel = null;
                Object.keys(otimRenkoVivo).forEach((k) => delete otimRenkoVivo[k]);
                renderizarOtimizacaoRenko();
            } catch (e) {
                if (st) {
                    st.innerText = "Erro";
                    st.className = "text-xs font-bold px-2 py-1 rounded bg-[#ff3b30]/20 text-[#ff3b30]";
                }
                const corpo = document.getElementById("otim-candidatos");
                if (corpo) corpo.innerHTML = `<tr><td colspan="9" class="py-3 text-center text-[#ff3b30]">Falha ao carregar otimização: ${String(e && e.message || e)}</td></tr>`;
                adicionarLog("OTIMIZACAO", `falha ao carregar: ${e && e.message || e}`);
            } finally {
                otimCarregando = false;
            }
        }
        function renderizarOtimizacaoRenko() {
            if (!otimDados) return;
            const itens = Array.isArray(otimDados.ativos) ? otimDados.ativos : [];
            const st = document.getElementById("otim-status");
            if (st) {
                st.innerText = `${otimDados.com_dados || 0} com dados / ${otimDados.total_ativos || itens.length} ativos`;
                st.className = "text-xs font-bold px-2 py-1 rounded bg-[#00c805]/20 text-[#00c805]";
            }
            const fonte = document.getElementById("otim-fonte");
            if (fonte) fonte.innerText = otimDados.fonte || "dados/caminhos";
            const resumo = document.getElementById("otim-resumo");
            if (resumo) resumo.innerText = `${itens.filter((it) => !it.sem_dados).length} com ticks`;
            const selEl = document.getElementById("otim-select-ativo");
            if (selEl) {
                selEl.innerHTML = itens.map((it) => {
                    const cur = otimFmtBrick(it.brick_atual, it.ativo);
                    const sug = otimFmtBrick(it.brick_sugerido, it.ativo);
                    return `<option value="${it.ativo}" ${it.ativo === otimAtivoSel ? "selected" : ""}>${it.ativo} (${cur} → ${sug})</option>`;
                }).join("");
            }
            const lista = document.getElementById("otim-lista");
            if (lista) {
                lista.innerHTML = itens.length ? itens.map((it) => {
                    const sel = it.ativo === otimAtivoSel;
                    const live = estado[it.ativo] || {};
                    const preco = Number(live.last || it.preco_atual || it.preco_ref || 0);
                    const cur = otimFmtBrick(it.brick_atual, it.ativo);
                    const sug = otimFmtBrick(it.brick_sugerido, it.ativo);
                    return `<button type="button" onclick="selecionarAtivoOtimizacao('${it.ativo}')" class="px-2.5 py-1 rounded-lg border flex items-center gap-2 ${sel ? "border-[#00c805]/60 bg-[#00c805]/10 text-white" : "border-[#2a2a2a] bg-[#121212]/50 hover:bg-[#1e1e1e] text-slate-300"} cursor-pointer">
                        <span class="font-bold">${it.ativo}</span>
                        <span id="otim-preco-${it.ativo}" class="text-[11px] text-[#9aa0a6]">${preco > 0 ? formatarPreco(preco, it.ativo) : "--"}</span>
                        <span class="text-[10px] text-[#9aa0a6]">${cur}→<span class="text-emerald-400">${sug}</span></span>
                    </button>`;
                }).join("") : '<div class="text-[11px] text-[#9aa0a6]">Nenhum ativo disponível.</div>';
            }
            renderizarDetalheOtimizacao();
        }
        function selecionarAtivoOtimizacao(ativo) {
            otimAtivoSel = ativo;
            otimBrickVisivel = null;
            objectKeysResetRenkoOtim(ativo);
            renderizarOtimizacaoRenko();
        }
        function objectKeysResetRenkoOtim(ativo) {
            if (ativo) delete otimRenkoVivo[ativo];
        }
        function otimGarantirRenkoVivo(ativo) {
            const brick = otimPreviewBrickAtual();
            if (!ativo || !(brick > 0)) return null;
            let st = otimRenkoVivo[ativo];
            if (st && Math.abs(Number(st.brick) - brick) <= 1e-9) return st;
            st = { brick, base: null, dir: null, bricks: [], lastPx: null };
            otimRenkoVivo[ativo] = st;
            const h = historico[ativo] || {};
            const precos = Array.isArray(h.precos) ? h.precos.slice(-600) : [];
            precos.forEach((p) => {
                const px = Number(p);
                if (isFinite(px) && px > 0) otimAlimentarRenkoVivo(ativo, px);
            });
            return otimRenkoVivo[ativo];
        }
        function otimAlimentarRenkoVivo(ativo, preco) {
            const brick = otimPreviewBrickAtual();
            if (!ativo || !(brick > 0) || !(preco > 0)) return;
            let st = otimRenkoVivo[ativo];
            if (!st || Math.abs(Number(st.brick) - brick) > 1e-9) {
                st = { brick, base: null, dir: null, bricks: [], lastPx: null };
                otimRenkoVivo[ativo] = st;
            }
            if (st.base === null) {
                st.base = preco;
                st.lastPx = preco;
                return;
            }
            const eps = brick * 1e-9;
            let guarda = 0;
            while (preco >= st.base + brick - eps && guarda < 50) {
                st.base += brick;
                st.dir = 1;
                st.bricks.push({ dir: 1, close: st.base });
                guarda++;
            }
            while (preco <= st.base - brick + eps && guarda < 50) {
                st.base -= brick;
                st.dir = -1;
                st.bricks.push({ dir: -1, close: st.base });
                guarda++;
            }
            st.lastPx = preco;
            if (st.bricks.length > 240) st.bricks.splice(0, st.bricks.length - 240);
        }
        function previsualizarBrickOtimizacao(valor) {
            const v = Number(valor);
            if (!(v > 0)) return;
            otimBrickVisivel = v;
            if (otimAtivoSel) delete otimRenkoVivo[otimAtivoSel];
            renderizarDetalheOtimizacao();
        }
        function otimAtualizarBotaoAplicar(it) {
            const btn = document.getElementById("otim-btn-aplicar");
            if (!btn) return;
            const sug = Number(it && it.brick_sugerido) || 0;
            const cur = Number(it && it.brick_atual) || 0;
            const pt = Number(it && it.point) || 0;
            const igual = sug > 0 && cur > 0 && Math.abs(sug - cur) <= Math.max(1e-9, pt * 0.51);
            if (sug > 0 && !igual) {
                btn.disabled = false;
                btn.innerText = "Aplicar sugerido";
                btn.className = "px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-[#00c805]/20 text-[#00c805] hover:opacity-90 cursor-pointer";
            } else {
                btn.disabled = true;
                btn.innerText = sug > 0 ? "Sugerido já aplicado" : "Sem sugestão";
                btn.className = "px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-[#2a2a2a] text-[#9aa0a6] cursor-not-allowed";
            }
        }
        function renderizarDetalheOtimizacao() {
            const it = otimItemAtivo(otimAtivoSel);
            const nome = document.getElementById("otim-ativo-nome");
            const tag = document.getElementById("otim-ativo-tag");
            const atualEl = document.getElementById("otim-brick-atual");
            const sugEl = document.getElementById("otim-brick-sugerido");
            const melhorEl = document.getElementById("otim-melhor-info");
            const cobEl = document.getElementById("otim-cobertura");
            const prevEl = document.getElementById("otim-preview-info");
            const corpo = document.getElementById("otim-candidatos");
            if (!it) {
                if (nome) nome.innerText = "--";
                if (corpo) corpo.innerHTML = '<tr><td colspan="9" class="py-3 text-center text-[#9aa0a6]">Selecione um ativo.</td></tr>';
                otimAtualizarBotaoAplicar(null);
                return;
            }
            if (nome) nome.innerText = it.ativo;
            if (tag) tag.innerText = `${otimDados && otimDados.fonte || "dados/caminhos"} • ${it.sem_dados ? "sem ticks" : formatarNumero(Number(it.arquivos) || 0) + " arquivo(s)"}`;
            const moedaOtim = (otimDados && otimDados.moeda) || moedaPerfil();
            const simMoedaOtim = (otimDados && otimDados.simbolo_moeda) || simboloMoeda(moedaOtim);
            const segPadAtivo = it.seguranca_padrao_ativo || (otimDados && otimDados.seguranca_padrao) || {};
            const seg = it.seguranca || segPadAtivo || {};
            const segBe = Number(seg.break_even_usd ?? 5);
            const segGat = Number(seg.trailing_gatilho_usd ?? 10);
            const segDist = Number(seg.trailing_distancia_usd ?? 4);
            const segOrig = it.seguranca_origem || "padrao";
            const segAtivoEl = document.getElementById("otim-seg-ativo");
            const segTituloEl = document.getElementById("otim-seg-titulo");
            const segLblBe = document.getElementById("otim-seg-lbl-be");
            const segLblGat = document.getElementById("otim-seg-lbl-gat");
            const segLblDist = document.getElementById("otim-seg-lbl-dist");
            const segBeEl = document.getElementById("otim-seg-be");
            const segGatEl = document.getElementById("otim-seg-gatilho");
            const segDistEl = document.getElementById("otim-seg-dist");
            const segInfoEl = document.getElementById("otim-seg-info");
            const segStatusEl = document.getElementById("otim-seg-status");
            if (segTituloEl) segTituloEl.innerHTML = `Segurança em ${moedaOtim} — <span id="otim-seg-ativo">${it.ativo}</span>`;
            else if (segAtivoEl) segAtivoEl.innerText = it.ativo;
            if (segLblBe) segLblBe.innerText = `Break-even (${simMoedaOtim})`;
            if (segLblGat) segLblGat.innerText = `Trailing gatilho (${simMoedaOtim})`;
            if (segLblDist) segLblDist.innerText = `Trailing distância (${simMoedaOtim})`;
            if (segBeEl) segBeEl.value = segBe;
            if (segGatEl) segGatEl.value = segGat;
            if (segDistEl) segDistEl.value = segDist;
            if (segInfoEl) segInfoEl.innerText = `Padrão calibrado ${it.ativo}: ${simMoedaOtim} ${formatarNumero(Number(segPadAtivo.break_even_usd ?? segBe), 2)} / ${formatarNumero(Number(segPadAtivo.trailing_gatilho_usd ?? segGat), 2)} / ${formatarNumero(Number(segPadAtivo.trailing_distancia_usd ?? segDist), 2)} • Ativo: BE ${simMoedaOtim} ${formatarNumero(segBe, 2)} • TS ${simMoedaOtim} ${formatarNumero(segGat, 2)} / dist ${simMoedaOtim} ${formatarNumero(segDist, 2)}`;
            if (segStatusEl) {
                segStatusEl.innerText = segOrig === "custom" ? `✓ Salvo (custom) • ${it.ativo}` : `✓ Padrão salvo • ${it.ativo}`;
                segStatusEl.className = `text-[10px] font-mono ${segOrig === "custom" ? "text-[#00c805]" : "text-amber-300"}`;
            }
            const cur = Number(it.brick_atual) || 0;
            const sug = Number(it.brick_sugerido) || 0;
            if (atualEl) atualEl.innerText = otimFmtBrick(cur, it.ativo);
            if (sugEl) sugEl.innerText = sug > 0 ? otimFmtBrick(sug, it.ativo) + ` (${formatarNumero(Number((it.melhor || {}).brick_bps) || 0, 2)} bps)` : "--";
            otimAtualizarBotaoAplicar(it);
            const melhor = it.melhor;
            if (melhorEl) {
                if (it.sem_dados) {
                    melhorEl.innerText = "Sem dados coletados para este ativo. Abra o gráfico no MT5 para começar a coletar ticks.";
                } else if (melhor) {
                    const pf = melhor.profit_factor === null ? (Number(melhor.gross_profit_bps) > 0 ? "∞" : "--") : formatarNumero(Number(melhor.profit_factor) || 0, 2);
                    const ganho = it.ganho_bps === null || it.ganho_bps === undefined ? "--" : (Number(it.ganho_bps) > 0 ? "+" : "") + formatarNumero(Number(it.ganho_bps), 2) + " bps";
                    melhorEl.innerText = `Sugestão: ${otimFmtBrick(sug, it.ativo)} • ${formatarNumero(Number(melhor.trades) || 0)} trades • ${melhor.win_rate === null ? "--" : formatarNumero(Number(melhor.win_rate), 1) + "%"} acertos • PnL ${formatarNumero(Number(melhor.pnl_bps) || 0, 2)} bps • PF ${pf} • ganho vs atual ${ganho} • ${it.melhor_motivo || ""}`;
                } else {
                    melhorEl.innerText = it.melhor_motivo || "Sem sugestão para este ativo.";
                }
            }
            if (cobEl) {
                if (it.sem_dados) cobEl.innerText = "Cobertura: sem ticks coletados";
                else {
                    const custoTxt = it.custo_rt_bps !== undefined && it.custo_rt_bps !== null
                        ? ` • custo RT ${formatarNumero(Number(it.custo_rt_bps), 2)} bps (piso ${formatarNumero(Number(it.brick_min_bps || 0), 2)} bps)`
                        : "";
                    cobEl.innerText = `Cobertura: ${formatarNumero(Number(it.arquivos) || 0)} arq. • ${formatarNumero(Number(it.pontos) || 0)} ticks • ${formatarNumero(Number(it.duracao_h) || 0, 1)}h (${otimDataHora(it.inicio)} → ${otimDataHora(it.fim)})${custoTxt}`;
                }
            }
            const preview = otimPreviewBrickAtual();
            if (prevEl) {
                const bps = Number(it.preco_ref) > 0 ? preview / Number(it.preco_ref) * 10000 : 0;
                prevEl.innerText = preview > 0 ? `Renko ao vivo: brick ${otimFmtBrick(preview, it.ativo)} • ${formatarNumero(bps, 2)} bps` : "Renko ao vivo: --";
            }
            const renkoInfo = document.getElementById("otim-renko-info");
            if (renkoInfo) renkoInfo.innerText = "Renko ao vivo (tick a tick, sem velas M1) • use Ver para testar outro brick";
            if (corpo) {
                const cands = Array.isArray(it.candidatos) ? it.candidatos : [];
                if (!cands.length) {
                    corpo.innerHTML = '<tr><td colspan="9" class="py-3 text-center text-[#9aa0a6]">Sem candidatos: este ativo ainda não tem ticks coletados.</td></tr>';
                } else {
                    corpo.innerHTML = cands.map((c) => {
                        const b = Number(c.brick) || 0;
                        const isAtual = cur > 0 && Math.abs(b - cur) <= Math.max(1e-9, (Number(it.point) || 0) * 0.51);
                        const isRec = !!c.recomendado;
                        const isAbaixo = !!c.abaixo_piso;
                        const isPrev = Math.abs(b - preview) <= Math.max(1e-9, (Number(it.tick_negociacao || it.point) || 0) * 0.51);
                        const pnl = Number(c.pnl_bps) || 0;
                        const pnlBruto = Number(c.pnl_bruto_bps ?? pnl);
                        const custoTot = Number(c.custo_total_bps ?? 0);
                        const corPnl = pnl > 0 ? "text-[#00c805]" : pnl < 0 ? "text-[#ff3b30]" : "text-slate-300";
                        const pf = c.profit_factor === null ? (Number(c.gross_profit_bps) > 0 ? "∞" : "--") : formatarNumero(Number(c.profit_factor) || 0, 2);
                        const tipPnl = `Bruto: ${pnlBruto > 0 ? "+" : ""}${formatarNumero(pnlBruto, 2)} bps | Custo: -${formatarNumero(custoTot, 2)} bps | Líquido: ${pnl > 0 ? "+" : ""}${formatarNumero(pnl, 2)} bps`;
                        const marca = `${isRec ? '<span class="ml-1 px-1 rounded bg-[#00c805]/20 text-[#00c805] text-[9px]">sugerido</span>' : ''}${isAtual ? '<span class="ml-1 px-1 rounded bg-sky-500/20 text-sky-300 text-[9px]">atual</span>' : ''}${isAbaixo ? '<span class="ml-1 px-1 rounded bg-amber-500/20 text-amber-300 text-[9px]" title="Menor que 2,5x o custo round-trip">&lt;piso</span>' : ''}`;
                        return `<tr class="border-b border-[#2a2a2a]/60 ${isPrev ? "bg-sky-500/10" : isRec ? "bg-[#00c805]/10" : ""} ${isAbaixo ? "opacity-75" : ""}">
                            <td class="py-1 pr-2 font-bold text-white whitespace-nowrap">${otimFmtBrick(b, it.ativo)}${marca}</td>
                            <td class="py-1 pr-2 text-right">${c.brick_bps === null ? "--" : formatarNumero(Number(c.brick_bps), 2)}</td>
                            <td class="py-1 pr-2 text-right">${formatarNumero(Number(c.tijolos) || 0)}</td>
                            <td class="py-1 pr-2 text-right">${formatarNumero(Number(c.trades) || 0)}</td>
                            <td class="py-1 pr-2 text-right">${c.win_rate === null ? "--" : formatarNumero(Number(c.win_rate), 1) + "%"}</td>
                            <td class="py-1 pr-2 text-right ${corPnl}" title="${tipPnl}">${pnl > 0 ? "+" : ""}${formatarNumero(pnl, 2)}</td>
                            <td class="py-1 pr-2 text-right">${pf}</td>
                            <td class="py-1 pr-2 text-right">${formatarNumero(Number(c.max_drawdown_bps) || 0, 2)}</td>
                            <td class="py-1 text-right whitespace-nowrap">
                                <button type="button" onclick="previsualizarBrickOtimizacao(${b})" class="px-1.5 py-0.5 rounded bg-[#2a2a2a] hover:bg-[#3a3a3a] text-sky-300 text-[10px] cursor-pointer">Ver</button>
                                <button type="button" onclick="aplicarBrickOtimizacao(${b})" class="px-1.5 py-0.5 rounded bg-[#00c805]/20 hover:opacity-90 text-[#00c805] text-[10px] cursor-pointer">Aplicar</button>
                            </td>
                        </tr>`;
                    }).join("");
                }
            }
            otimGarantirRenkoVivo(it.ativo);
            atualizarOtimizacaoAoVivo(null);
        }
        async function aplicarBrickOtimizacaoSugerido() {
            const it = otimItemAtivo(otimAtivoSel);
            if (it && Number(it.brick_sugerido) > 0) await aplicarBrickOtimizacao(Number(it.brick_sugerido));
        }
        async function aplicarBrickOtimizacao(valor) {
            const sym = otimAtivoSel;
            const brick = Number(valor);
            if (!sym || !(brick > 0)) return;
            if (!window.confirm(`Aplicar o brick ${otimFmtBrick(brick, sym)} no robô para ${sym}?`)) return;
            try {
                const resp = await fetch("/api/configuracao/ativo", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ ativo: sym, brick_size: brick }),
                });
                if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                renkoBlocosRobo[sym] = brick;
                const it = otimItemAtivo(sym);
                if (it) {
                    it.brick_atual = brick;
                    const cand = (it.candidatos || []).find((c) => Math.abs(Number(c.brick) - brick) <= 1e-9);
                    if (cand) it.atual = cand;
                    if (it.melhor && it.atual) it.ganho_bps = Math.round((Number(it.melhor.pnl_bps) - Number(it.atual.pnl_bps)) * 100) / 100;
                }
                otimBrickVisivel = brick;
                renderizarOtimizacaoRenko();
                adicionarLog("OTIMIZACAO", `brick ${sym} aplicado: ${otimFmtBrick(brick, sym)}`);
            } catch (e) {
                adicionarLog("OTIMIZACAO", `falha ao aplicar brick ${sym}: ${e && e.message || e}`);
                const st = document.getElementById("otim-status");
                if (st) {
                    st.innerText = "Erro ao aplicar";
                    st.className = "text-xs font-bold px-2 py-1 rounded bg-[#ff3b30]/20 text-[#ff3b30]";
                }
            }
        }
        async function salvarSegurancaOtimizacao() {
            const sym = otimAtivoSel;
            const it = otimItemAtivo(sym);
            if (!sym || !it) return;
            const be = Number(String((document.getElementById("otim-seg-be") || {}).value || "").replace(",", "."));
            const gat = Number(String((document.getElementById("otim-seg-gatilho") || {}).value || "").replace(",", "."));
            const dist = Number(String((document.getElementById("otim-seg-dist") || {}).value || "").replace(",", "."));
            const statusEl = document.getElementById("otim-seg-status");
            const btn = document.getElementById("otim-btn-salvar-seg");
            let erro = null;
            if (!isFinite(be) || !isFinite(gat) || !isFinite(dist)) erro = "informe números válidos";
            else if (be < 0 || gat < 0) erro = "break-even e gatilho devem ser >= 0";
            else if (!(dist > 0)) erro = "a distância do trailing deve ser > 0";
            else if (gat > 0 && dist > gat) erro = "a distância não pode ser maior que o gatilho do trailing";
            if (erro) {
                if (statusEl) { statusEl.innerText = `Erro: ${erro}`; statusEl.className = "text-[10px] font-mono text-[#ff3b30]"; }
                adicionarLog("OTIMIZACAO", `${sym}: segurança inválida — ${erro}`);
                return;
            }
            const txtOrig = btn ? btn.innerText : "";
            if (btn) { btn.disabled = true; btn.innerText = "Salvando..."; }
            try {
                const resp = await fetch("/api/configuracao/ativo", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ ativo: sym, break_even_usd: be, trailing_gatilho_usd: gat, trailing_distancia_usd: dist }),
                });
                if (!resp.ok) {
                    let det = `HTTP ${resp.status}`;
                    try { const j = await resp.json(); if (j && j.detail) det = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch (e) {}
                    throw new Error(det);
                }
                const dados = await resp.json();
                it.seguranca = (dados && dados.seguranca) || { break_even_usd: be, trailing_gatilho_usd: gat, trailing_distancia_usd: dist };
                it.seguranca_origem = (dados && dados.seguranca_origem) || "custom";
                const moedaOtim = (otimDados && otimDados.moeda) || moedaPerfil();
                const simMoedaOtim = (otimDados && otimDados.simbolo_moeda) || simboloMoeda(moedaOtim);
                const segPadAtivo = it.seguranca_padrao_ativo || {};
                const infoEl = document.getElementById("otim-seg-info");
                if (infoEl) infoEl.innerText = `Padrão calibrado ${sym}: ${simMoedaOtim} ${formatarNumero(Number(segPadAtivo.break_even_usd ?? be), 2)} / ${formatarNumero(Number(segPadAtivo.trailing_gatilho_usd ?? gat), 2)} / ${formatarNumero(Number(segPadAtivo.trailing_distancia_usd ?? dist), 2)} • Ativo: BE ${simMoedaOtim} ${formatarNumero(be, 2)} • TS ${simMoedaOtim} ${formatarNumero(gat, 2)} / dist ${simMoedaOtim} ${formatarNumero(dist, 2)}`;
                if (statusEl) { statusEl.innerText = `✓ Salvo (${it.seguranca_origem}) • ${sym}`; statusEl.className = "text-[10px] font-mono text-[#00c805]"; }
                if (btn) btn.innerText = "✓ Salvo";
                adicionarLog("OTIMIZACAO", `${sym}: segurança ${moedaOtim} salva — BE=${be} gatilho=${gat} distância=${dist}`);
            } catch (e) {
                if (statusEl) { statusEl.innerText = `Erro: ${e && e.message || e}`; statusEl.className = "text-[10px] font-mono text-[#ff3b30]"; }
                if (btn) btn.innerText = "Erro";
                adicionarLog("OTIMIZACAO", `${sym}: falha ao salvar segurança — ${e && e.message || e}`);
            } finally {
                if (btn) setTimeout(() => { btn.disabled = false; btn.innerText = txtOrig; }, 1400);
            }
        }
        async function restaurarSegurancaPadraoAtivo() {
            const sym = otimAtivoSel;
            const it = otimItemAtivo(sym);
            if (!sym || !it) return;
            const statusEl = document.getElementById("otim-seg-status");
            try {
                const resp = await fetch("/api/configuracao/ativo", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ ativo: sym, restaurar_seguranca_padrao: true }),
                });
                if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                const dados = await resp.json();
                it.seguranca = (dados && dados.seguranca) || it.seguranca_padrao_ativo;
                it.seguranca_origem = "padrao";
                renderizarDetalheOtimizacao();
                adicionarLog("OTIMIZACAO", `${sym}: segurança padrão restaurada e salva`);
            } catch (e) {
                if (statusEl) { statusEl.innerText = `Erro: ${e && e.message || e}`; statusEl.className = "text-[10px] font-mono text-[#ff3b30]"; }
                adicionarLog("OTIMIZACAO", `${sym}: falha ao restaurar segurança padrão — ${e && e.message || e}`);
            }
        }
        function desenharRenkoOtimizacao() {
            const canvas = document.getElementById("otim-renko-canvas");
            if (!canvas) return;
            const largura = canvas.clientWidth || 0;
            const altura = canvas.clientHeight || 0;
            if (largura <= 0 || altura <= 0) return;
            const dpr = window.devicePixelRatio || 1;
            if (canvas.width !== Math.round(largura * dpr) || canvas.height !== Math.round(altura * dpr)) {
                canvas.width = Math.round(largura * dpr);
                canvas.height = Math.round(altura * dpr);
            }
            const ctx = canvas.getContext("2d");
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            ctx.clearRect(0, 0, largura, altura);
            ctx.fillStyle = "#9aa0a6";
            ctx.font = "11px monospace";
            const sym = otimAtivoSel;
            const st = sym ? otimGarantirRenkoVivo(sym) : null;
            if (!st || !st.bricks.length) {
                ctx.fillText("Aguardando ticks ao vivo para formar o primeiro tijolo Renko...", 12, altura / 2);
                return;
            }
            const brick = st.brick;
            const padL = 8, padR = 64, padT = 10, padB = 18;
            const plotW = Math.max(10, largura - padL - padR);
            const plotH = Math.max(10, altura - padT - padB);
            const slot = 10;
            const quantos = Math.max(1, Math.min(st.bricks.length, Math.floor(plotW / slot)));
            const visiveis = st.bricks.slice(-quantos);
            let minP = st.base, maxP = st.base;
            visiveis.forEach((b) => { minP = Math.min(minP, b.close - brick, b.close); maxP = Math.max(maxP, b.close + brick, b.close); });
            if (st.lastPx) { minP = Math.min(minP, st.lastPx); maxP = Math.max(maxP, st.lastPx); }
            const range = Math.max(brick, maxP - minP);
            const yDe = (p) => padT + (maxP - p) / range * plotH;
            ctx.strokeStyle = "rgba(255,255,255,0.06)";
            ctx.lineWidth = 1;
            for (let i = 0; i <= 4; i++) {
                const y = padT + plotH * i / 4;
                ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(padL + plotW, y); ctx.stroke();
            }
            const larguraCorpo = Math.max(3, slot - 3);
            visiveis.forEach((b, i) => {
                const x = padL + i * slot + (slot - larguraCorpo) / 2;
                const y1 = yDe(b.close);
                const y2 = yDe(b.close - b.dir * brick);
                const yTop = Math.min(y1, y2);
                const h = Math.max(1, Math.abs(y2 - y1));
                ctx.fillStyle = b.dir > 0 ? "rgba(0,200,5,0.85)" : "rgba(255,59,48,0.85)";
                ctx.fillRect(x, yTop, larguraCorpo, h);
                ctx.strokeStyle = b.dir > 0 ? "#00c805" : "#ff3b30";
                ctx.strokeRect(x + 0.5, yTop + 0.5, Math.max(1, larguraCorpo - 1), Math.max(1, h - 1));
            });
            if (st.lastPx) {
                const yLast = yDe(st.lastPx);
                ctx.strokeStyle = "rgba(255,255,255,0.25)";
                ctx.setLineDash([3, 3]);
                ctx.beginPath(); ctx.moveTo(padL, yLast); ctx.lineTo(padL + plotW, yLast); ctx.stroke();
                ctx.setLineDash([]);
            }
            ctx.fillStyle = "#9aa0a6";
            ctx.font = "10px monospace";
            ctx.fillText(otimFmtBrick(maxP, sym), padL + plotW + 4, padT + 8);
            ctx.fillText(otimFmtBrick(minP, sym), padL + plotW + 4, padT + plotH);
            ctx.fillStyle = "#e2e8f0";
            ctx.fillText(`${visiveis.length} tijolo(s)`, padL, altura - 5);
        }
        function atualizarOtimizacaoAoVivo(dados) {
            if (abaAtual !== "otimizacao" || !otimDados || !otimAtivoSel) return;
            const sym = otimAtivoSel;
            const it = otimItemAtivo(sym);
            if (!it) return;
            const live = (dados && String(dados.ativo || "").toUpperCase() === sym) ? dados : (estado[sym] || null);
            const stAtivo = document.getElementById("otim-ativo-status");
            const metricas = document.getElementById("otim-vivo-metricas");
            if (live) {
                const px = Number(live.last) || 0;
                const delta = Number(live.delta) || 0;
                const imb = Number(live.imbalance) || 0;
                const hist = Number(live.direcao_macd) || 0;
                const pode = !!live.pode_operar;
                if (stAtivo) {
                    stAtivo.innerText = pode ? "OPERANDO" : "BLOQUEADO";
                    stAtivo.className = `text-[10px] font-bold px-1.5 py-0.5 rounded ${pode ? "bg-[#00c805]/20 text-[#00c805]" : "bg-[#ff3b30]/20 text-[#ff3b30]"}`;
                }
                if (metricas) {
                    metricas.innerText = `Preço ${formatarPreco(px, sym)} • Delta ${formatarNumero(delta)} • Imbalance ${formatarNumero(imb, 2)} • MACD hist ${formatarNumero(hist, 4)} • Regime ${live.regime || "--"} • ${live.dentro_horario ? "horário ok" : "fora do horário"}`;
                }
                const span = document.getElementById(`otim-preco-${sym}`);
                if (span) span.innerText = formatarPreco(px, sym);
                if (px > 0) otimAlimentarRenkoVivo(sym, px);
            } else if (metricas) {
                metricas.innerText = "Aguardando telemetria ao vivo deste ativo...";
            }
            const agora = Date.now();
            if (agora - otimUltimoDesenho >= 80) {
                otimUltimoDesenho = agora;
                desenharRenkoOtimizacao();
            }
        }
        window.addEventListener("resize", () => { if (abaAtual === "otimizacao") desenharRenkoOtimizacao(); });

        // ---------- Navegacao por Paginas (Menu 3 tracos) ----------
        let abaAtual = "grafico";
        let abaOpsAtual = "TODAS";
        let ultimasOperacoes = null;
        let menuPaginasAberto = false;
        const PAGINAS_META = {
            grafico: { titulo: "Gráfico", sub: "Visualização principal sem barra de rolagem" },
            telemetria: { titulo: "Telemetria", sub: "Métricas em tempo real, microestrutura, eventos e stream WebSocket" },
            ativos: { titulo: "Configuração dos Ativos", sub: "Calibração operacional (desvinculada do gráfico) e estatísticas reais" },
            painel: { titulo: "Painel & Risco", sub: "Alertas ao operador, Contexto IA, gestão de risco e resumo do executor" },
            operacoes: { titulo: "Operações", sub: "Posições reais MT5, Giro Hedge Renko e histórico de decisões" },
            eficiencia: { titulo: "Eficiência", sub: "Taxa de acerto, motivos de saída e PnL por ativo" },
            otimizacao: { titulo: "Otimização Renko", sub: "Brick Renko + MACD por ativo com ticks coletados e ativo ao vivo" },
            camadas: { titulo: "Camadas", sub: "Pipeline completo das 7 camadas por ativo" },
            laboratorio: { titulo: "Laboratório", sub: "Métricas por ativo, regras de saída e medição inicial (v1)" },
        };
        const PAGINAS_SECUNDARIAS = ["telemetria", "ativos", "painel", "operacoes", "eficiencia", "otimizacao", "camadas", "laboratorio"];
        const ABAS = ["grafico", ...PAGINAS_SECUNDARIAS];

        function abrirMenuPaginas() {
            menuPaginasAberto = true;
            const m = document.getElementById("nav-paginas-menu");
            const b = document.getElementById("nav-paginas-backdrop");
            if (m) m.classList.add("open");
            if (b) b.classList.add("open");
        }
        function fecharMenuPaginas() {
            menuPaginasAberto = false;
            const m = document.getElementById("nav-paginas-menu");
            const b = document.getElementById("nav-paginas-backdrop");
            if (m) m.classList.remove("open");
            if (b) b.classList.remove("open");
        }
        function alternarMenuPaginas() {
            if (menuPaginasAberto) fecharMenuPaginas();
            else abrirMenuPaginas();
        }
        function mostrarPagina(pagina) {
            const alvo = PAGINAS_META[pagina] ? pagina : "grafico";
            abaAtual = alvo;
            fecharMenuPaginas();
            const ehGrafico = alvo === "grafico";
            const viewGrafico = document.getElementById("view-grafico");
            const wrapSec = document.getElementById("view-paginas-wrap");
            const topbar = document.getElementById("page-topbar");
            if (viewGrafico) viewGrafico.classList.toggle("hidden", !ehGrafico);
            if (wrapSec) {
                wrapSec.classList.toggle("hidden", ehGrafico);
                if (!ehGrafico) wrapSec.scrollTop = 0;
            }
            if (topbar) topbar.classList.toggle("hidden", ehGrafico);

            PAGINAS_SECUNDARIAS.forEach((nome) => {
                const view = document.getElementById(`view-${nome}`);
                if (view) view.classList.toggle("hidden", alvo !== nome);
            });
            ABAS.forEach((nome) => {
                const navItem = document.getElementById(`nav-item-${nome}`);
                if (navItem) navItem.classList.toggle("active", alvo === nome);
            });

            const meta = PAGINAS_META[alvo];
            const elTit = document.getElementById("page-topbar-titulo");
            const elSub = document.getElementById("page-topbar-sub");
            const elMob = document.getElementById("mobile-pagina-nome");
            if (elTit) elTit.innerText = meta.titulo;
            if (elSub) elSub.innerText = meta.sub;
            if (elMob) elMob.innerText = meta.titulo;

            atualizarMacdNoGrafico();
            if (ehGrafico) {
                requestAnimationFrame(() => {
                    notificarResizeGrafico();
                    desenharGraficoPrincipal();
                    atualizarMacdNoGrafico();
                });
            } else {
                atualizarMetricas();
                if (alvo === "ativos") carregarConfiguracaoAtivos();
                if (alvo === "painel") carregarAlertas();
                if (alvo === "operacoes") carregarOperacoes();
                if (alvo === "eficiencia") carregarEficiencia();
                if (alvo === "otimizacao") carregarOtimizacaoRenko();
                if (alvo === "camadas") { carregarControlesAtivos(); carregarCamadas(); }
                if (alvo === "laboratorio") carregarLaboratorio();
            }
        }
        function mostrarAba(aba) {
            mostrarPagina(aba);
        }

        // ---------- Aba Configuracao dos Ativos ----------
        let ultimoConfigAtivos = null;
        async function carregarConfiguracaoAtivos() {
            const lista = document.getElementById("ativos-cfg-lista");
            try {
                const resp = await fetch(`${API_URL}/api/configuracao/ativos`);
                if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                const dados = await resp.json();
                ultimoConfigAtivos = dados;
                if (Array.isArray(dados.ativos)) {
                    dados.ativos.forEach((it) => {
                        const b = Number(it.giro && it.giro.brick_operacional);
                        if (isFinite(b) && b > 0) renkoBlocosRobo[it.ativo] = b;
                    });
                }
                renderizarConfiguracaoAtivos(dados);
            } catch (erro) {
                if (lista) lista.innerHTML = `<div class="yf-card p-4 text-xs text-rose-400">Erro ao carregar configuração dos ativos: ${erro.message}</div>`;
            }
        }
        function renderizarConfiguracaoAtivos(dados) {
            const perfil = dados.perfil || {};
            const moeda = perfil.moeda || (ehPerfilB3() ? "BRL" : "USD");
            const fmtVal = (v) => formatarMoeda(v, 2, moeda);
            const fmtAbs = (v) => {
                const n = Number(v);
                return isFinite(n) ? `${simboloMoeda(moeda)} ${formatarNumero(Math.abs(n), 2)}` : "--";
            };
            const setTxt = (id, txt) => { const el = document.getElementById(id); if (el) el.innerText = txt; };

            setTxt("acfg-perfil", `${perfil.mercado || "--"} · DEMO ${perfil.conta_demo || "--"}`);
            setTxt("acfg-moeda", `Moeda: ${moeda} (${perfil.simbolo_moeda || "$"})`);
            const macdAtivos = Array.isArray(perfil.macd_zero_ativos) ? perfil.macd_zero_ativos : [];
            const macdQtd = Number(perfil.total_macd_zero) || macdAtivos.length || 0;
            const macdTxt = macdQtd > 0
                ? `${macdAtivos.join(", ")}${perfil.macd_stop_zero === false ? " (saída 0 OFF)" : " (1º bloco + saída 0)"}`
                : "desligado";
            setTxt("acfg-estrategias", `${perfil.total_telemetria || 0} Telemetria · ${perfil.total_giro || 0} Giro · ${macdQtd} MACD Zero`);
            setTxt("acfg-estrategias-sub", `Modo Giro: ${perfil.giro_modo || "hedge_b3"} · MACD Zero: ${macdTxt}`);
            setTxt("acfg-score", `Score mín.: ${perfil.score_minimo ?? "--"} / 100`);
            setTxt("acfg-score-sub", perfil.corr_b3_ativa ? "Correlação Inversa WIN×WDO: ON" : "Volume real + VWAP + ATR + M5");
            setTxt("acfg-giro-prot", `${perfil.giro_max_lado || 5}×${perfil.giro_max_lado || 5} · Espaço ${perfil.giro_espaco_bricks || 2}× brick`);
            setTxt("acfg-giro-prot-sub", `Stop Emergência padrão: -${fmtAbs(perfil.stop_emerg_padrao || 0)}`);
            if (dados.atualizado_em) {
                setTxt("ativos-cfg-atualizado", `Atualizado ${new Date(dados.atualizado_em).toLocaleTimeString("pt-BR")}`);
            }

            const lista = document.getElementById("ativos-cfg-lista");
            if (!lista) return;
            const abertosPrev = new Set();
            lista.querySelectorAll("details[data-acfg-card]").forEach((det) => {
                if (det.open) abertosPrev.add(det.getAttribute("data-acfg-card"));
            });
            const itens = Array.isArray(dados.ativos) ? dados.ativos : [];
            const selCfg = document.getElementById("acfg-select-ativo");
            if (selCfg) {
                const atualSel = selCfg.value;
                selCfg.innerHTML = itens.map((it) => `<option value="${it.ativo}" ${it.ativo === atualSel ? "selected" : ""}>${it.ativo}</option>`).join("");
            }
            if (!itens.length) {
                lista.innerHTML = `<div class="yf-card p-5 text-sm text-[#9aa0a6]">Nenhum ativo encontrado neste perfil.</div>`;
                return;
            }

            const corPnl = (v) => (Number(v) > 0 ? "text-[#00c805]" : (Number(v) < 0 ? "text-[#ff3b30]" : "text-slate-300"));
            lista.innerHTML = itens.map((it, idx) => {
                const sym = it.ativo;
                const m = it.mercado || {};
                const g = it.giro || {};
                const t = it.telemetria || {};
                const h = it.hoje || {};
                const hist = it.historico || {};
                const cam = it.caminhos || {};
                const pausado = String(it.controle || "PLAY").toUpperCase() === "PAUSE";
                const ehRev = it.modo_telemetria === "REVERSAO";
                const pf = precisaoDoAtivo(sym);
                const casas = Math.max(pf.precision, 2);
                const brickVal = g.brick_operacional > 0 ? Number(Number(g.brick_operacional).toFixed(casas)) : "";
                const passo = passoBlocoRenko(sym, Number(g.brick_operacional) || 1);
                const estaAberto = abertosPrev.has(sym) || (abertosPrev.size === 0 && idx === 0);

                const badgeTele = it.autorizado
                    ? `<span class="px-2 py-0.5 rounded text-[10px] font-bold bg-emerald-500/20 text-emerald-300">TELE ON</span>`
                    : `<span class="px-2 py-0.5 rounded text-[10px] font-bold bg-slate-700/40 text-slate-400">TELE OFF</span>`;
                const badgeGiro = it.giro_habilitado
                    ? `<span class="px-2 py-0.5 rounded text-[10px] font-bold bg-sky-500/20 text-sky-300">GIRO ON</span>`
                    : `<span class="px-2 py-0.5 rounded text-[10px] font-bold bg-slate-700/40 text-slate-400">GIRO OFF</span>`;
                const badgeMacdZero = it.macd_zero_habilitado
                    ? `<span class="px-2 py-0.5 rounded text-[10px] font-bold bg-amber-500/20 text-amber-300" title="Estratégia MACD_ZERO: entra no 1º bloco após cruzamento e sai ao cruzar zero">MACD 0 ON</span>`
                    : "";
                const badgeModo = ehRev
                    ? `<span class="px-2 py-0.5 rounded text-[10px] font-bold bg-amber-500/20 text-amber-300">REVERSÃO</span>`
                    : `<span class="px-2 py-0.5 rounded text-[10px] font-bold bg-slate-600/30 text-slate-200">NORMAL</span>`;
                const btnPlay = pausado
                    ? `<button type="button" onclick="alternarControleConfigAtivo('${sym}','play')" class="px-2.5 py-1 rounded text-[11px] font-bold bg-[#00c805] text-black cursor-pointer">▶ Retomar</button>`
                    : `<button type="button" onclick="alternarControleConfigAtivo('${sym}','pause')" class="px-2.5 py-1 rounded text-[11px] font-bold bg-amber-500/20 text-amber-300 hover:bg-amber-500/30 cursor-pointer">⏸ Pausar</button>`;

                return `
                <details class="yf-card overflow-hidden group border border-[#2a2a2a] hover:border-[#3b4252] transition-colors" data-acfg-card="${sym}"${estaAberto ? " open" : ""}>
                    <summary class="list-none cursor-pointer px-4 py-3 flex flex-wrap items-center justify-between gap-2 select-none hover:bg-white/[0.02]">
                        <div class="flex flex-wrap items-center gap-2">
                            <span class="text-[#9aa0a6] text-xs transition-transform duration-150 group-open:rotate-90">▶</span>
                            <span class="text-sm font-extrabold font-mono text-white">${sym}</span>
                            ${badgeTele}${badgeGiro}${badgeMacdZero}${badgeModo}
                            <span class="text-xs font-mono text-slate-300 ml-1">Preço: <strong>${m.preco > 0 ? formatarPreco(m.preco) : "--"}</strong></span>
                            <span class="text-[11px] font-mono text-[#9aa0a6]">Brick: <strong class="text-white">${brickVal || "--"}</strong></span>
                            <span class="text-[11px] font-mono text-[#9aa0a6]">Lote Tel: <strong class="text-emerald-300">${t.lote ?? "--"}</strong></span>
                            <span class="text-[11px] font-mono text-[#9aa0a6]">Hoje: <strong class="${corPnl(h.realizado)}">${fmtVal(h.realizado || 0)}</strong></span>
                        </div>
                        <div class="flex items-center gap-2" onclick="event.stopPropagation()">
                            ${btnPlay}
                            <button type="button" onclick="selecionarAtivo('${sym}');mostrarPagina('grafico');" class="px-2.5 py-1 rounded text-[11px] font-semibold bg-[#2a2a2a] hover:bg-[#3a3a3a] text-slate-200 cursor-pointer">📈 Gráfico</button>
                        </div>
                    </summary>

                    <div class="px-4 pb-4 pt-3 border-t border-[#2a2a2a] space-y-2">
                        <!-- Linha 1: Giro Hedge Renko (Robo) -->
                        <div class="bg-[#121212]/70 border border-[#2a2a2a] rounded-lg px-3 py-2.5 flex flex-wrap items-center justify-between gap-3">
                            <div class="flex items-center gap-2 min-w-[190px]">
                                <span class="text-[11px] uppercase font-bold tracking-wider text-sky-300">Giro Hedge Renko</span>
                                <span class="text-[10px] font-mono text-[#9aa0a6]">Lote ${g.lote ?? "--"} · ${g.max_lado || 5}×${g.max_lado || 5} · ${g.espaco_bricks || 2}×</span>
                            </div>
                            <div class="flex flex-wrap items-center gap-2">
                                <label class="text-[11px] text-[#9aa0a6]">Brick:</label>
                                <input id="acfg-brick-${sym}" type="number" step="${passo}" min="0.00001" value="${brickVal}" oninput="atualizarPreviewBrickAtivo('${sym}', ${g.val_ponto || 0}, ${g.lote || 0}, ${m.preco || 0}, ${m.point || 0}, '${moeda}')" class="w-24 bg-[#1e1e1e] border border-[#333] rounded px-2 py-1 text-xs font-mono text-right text-white focus:outline-none focus:border-[#00c805]" />
                                <button type="button" onclick="salvarBrickConfigAtivo('${sym}', this)" class="px-2.5 py-1 rounded bg-sky-600 hover:bg-sky-500 text-[11px] font-bold text-white cursor-pointer">Salvar Brick</button>
                            </div>
                            <div id="acfg-brick-info-${sym}" class="text-[11px] font-mono text-slate-300">
                                ${g.brick_pts != null ? formatarNumero(g.brick_pts, 1) + " pts" : "--"} · ${g.brick_bps != null ? g.brick_bps + " bps" : "--"} · TP est.: <strong class="text-emerald-400">${g.tp_estimado != null ? fmtAbs(g.tp_estimado) : "--"}</strong>
                            </div>
                            <div class="text-[11px] font-mono text-[#9aa0a6] flex flex-wrap gap-x-3">
                                <span>Stop Emerg.: <strong class="text-amber-300">-${fmtAbs(g.stop_emerg || 0)}</strong></span>
                                <span>Pernas: <strong class="text-white">${g.qtd_compra || 0}C / ${g.qtd_venda || 0}V</strong></span>
                            </div>
                        </div>

                        <!-- Linha 2: Telemetria (Risco Individual) -->
                        <div class="bg-[#121212]/70 border border-[#2a2a2a] rounded-lg px-3 py-2.5 flex flex-wrap items-center justify-between gap-3">
                            <div class="min-w-[190px]">
                                <span class="text-[11px] uppercase font-bold tracking-wider text-emerald-300 block">Telemetria (Risco)</span>
                                <span class="text-[10px] font-mono text-[#9aa0a6]">Efetivo: ${t.stop_bps_efetivo ?? "--"}/${t.gain_bps_efetivo ?? "--"} bps${t.override_env_bps ? " (.env)" : ""} · ${it.modo_telemetria}</span>
                            </div>
                            <div class="flex flex-wrap items-center gap-2 text-xs font-mono">
                                <label class="text-[10px] text-[#9aa0a6]">SL% <input id="acfg-sl-${sym}" type="number" step="0.001" min="0.001" value="${t.stop_loss_pct ?? 0.15}" class="w-16 ml-1 bg-[#1e1e1e] border border-[#333] rounded px-1.5 py-1 text-xs text-right text-white" /></label>
                                <label class="text-[10px] text-[#9aa0a6]">TP% <input id="acfg-tp-${sym}" type="number" step="0.001" min="0.001" value="${t.take_profit_pct ?? 0.30}" class="w-16 ml-1 bg-[#1e1e1e] border border-[#333] rounded px-1.5 py-1 text-xs text-right text-white" /></label>
                                <label class="text-[10px] text-[#9aa0a6]">Lote <input id="acfg-lote-${sym}" type="number" step="0.01" min="0.01" value="${t.lote ?? 0.1}" class="w-16 ml-1 bg-[#1e1e1e] border border-[#333] rounded px-1.5 py-1 text-xs text-right text-white" /></label>
                                <label class="text-[10px] text-[#9aa0a6]">Cool(s) <input id="acfg-cool-${sym}" type="number" step="1" min="0" value="${t.cooldown_s ?? 120}" class="w-16 ml-1 bg-[#1e1e1e] border border-[#333] rounded px-1.5 py-1 text-xs text-right text-white" /></label>
                            </div>
                            <button type="button" onclick="salvarRiscoConfigAtivo('${sym}', this)" class="px-2.5 py-1 rounded bg-emerald-600 hover:bg-emerald-500 text-[11px] font-bold text-white cursor-pointer">Salvar Risco</button>
                        </div>

                        <!-- Linha 3: Estatisticas Reais -->
                        <div class="bg-[#121212]/70 border border-[#2a2a2a] rounded-lg px-3 py-2.5 flex flex-wrap items-center justify-between gap-3 text-[11px] font-mono">
                            <span class="text-[11px] uppercase font-bold tracking-wider text-amber-300 font-sans min-w-[140px]">Estatísticas Reais</span>
                            <div class="flex flex-wrap items-center gap-x-5 gap-y-1">
                                <span><span class="text-[#9aa0a6]">Spread:</span> ${m.spread_bps != null ? m.spread_bps + " bps" : "--"} · <span class="text-[#9aa0a6]">ATR 1m:</span> ${m.atr_m1_bps != null ? m.atr_m1_bps + " bps" : "--"}</span>
                                <span><span class="text-[#9aa0a6]">Hoje:</span> ${h.fechados || 0} (${h.wins || 0}W/${h.losses || 0}L${h.wr_pct != null ? " · " + h.wr_pct + "%" : ""}) · <strong class="${corPnl(h.realizado)}">${fmtVal(h.realizado || 0)}</strong></span>
                                <span><span class="text-[#9aa0a6]">Flut (${h.posicoes_abertas || 0}):</span> <strong class="${corPnl(h.flutuante_mt5)}">${fmtVal(h.flutuante_mt5 || 0)}</strong></span>
                                <span><span class="text-[#9aa0a6]">Hist (${hist.dias || 0}d):</span> ${hist.fechados || 0} (${hist.wr_pct != null ? hist.wr_pct + "%" : "--"}) · <strong class="${corPnl(hist.realizado)}">${fmtVal(hist.realizado || 0)}</strong></span>
                                <span><span class="text-[#9aa0a6]">Caminhos:</span> ${cam.total || 0}/${cam.executados || 0}ex · Score <strong class="text-sky-300">${cam.score_medio != null ? cam.score_medio : "--"}</strong></span>
                            </div>
                        </div>
                    </div>
                </details>`;
            }).join("");
        }
        function focarAtivoConfigAtivos(sym) {
            if (!sym) return;
            const el = document.querySelector(`details[data-acfg-card="${sym}"]`);
            if (el) {
                el.open = true;
                el.scrollIntoView({ behavior: "smooth", block: "nearest" });
            }
        }
        function atualizarPreviewBrickAtivo(sym, valPt, lote, preco, point, moeda) {
            const inp = document.getElementById(`acfg-brick-${sym}`);
            const box = document.getElementById(`acfg-brick-info-${sym}`);
            if (!inp || !box) return;
            const b = Number(String(inp.value).replace(",", "."));
            if (!isFinite(b) || b <= 0) return;
            const pts = point > 0 ? `${formatarNumero(b / point, 1)} pts` : "--";
            const bps = preco > 0 ? `${(b / preco * 10000).toFixed(2)} bps` : "--";
            const tp = (valPt > 0 && lote > 0) ? `${simboloMoeda(moeda)} ${formatarNumero(Math.abs(b * valPt * lote), 2)}` : "--";
            box.innerHTML = `${pts} · ${bps} · TP est.: <strong class="text-emerald-400">${tp}</strong>`;
        }
        async function salvarBrickConfigAtivo(sym, btn) {
            const inp = document.getElementById(`acfg-brick-${sym}`);
            if (!inp) return;
            const val = Number(String(inp.value).replace(",", "."));
            if (!isFinite(val) || val <= 0) {
                adicionarLog("ERRO", `${sym}: informe um brick operacional válido (> 0)`);
                return;
            }
            const txtOrig = btn ? btn.innerText : "";
            if (btn) { btn.disabled = true; btn.innerText = "Salvando..."; }
            const ok = await definirBlocoRobo(sym, val);
            if (btn) {
                btn.innerText = ok ? "✓ Salvo" : "Erro";
                setTimeout(() => { btn.disabled = false; btn.innerText = txtOrig; }, 1400);
            }
            if (ok) carregarConfiguracaoAtivos();
        }
        async function salvarRiscoConfigAtivo(sym, btn) {
            const sl = Number(String((document.getElementById(`acfg-sl-${sym}`) || {}).value || "").replace(",", "."));
            const tp = Number(String((document.getElementById(`acfg-tp-${sym}`) || {}).value || "").replace(",", "."));
            const lote = Number(String((document.getElementById(`acfg-lote-${sym}`) || {}).value || "").replace(",", "."));
            const cool = Number(String((document.getElementById(`acfg-cool-${sym}`) || {}).value || "").replace(",", "."));
            if (!(sl > 0) || !(tp > 0) || !(lote > 0) || !(cool >= 0)) {
                adicionarLog("ERRO", `${sym}: parâmetros de risco inválidos`);
                return;
            }
            const txtOrig = btn ? btn.innerText : "";
            if (btn) { btn.disabled = true; btn.innerText = "Salvando..."; }
            try {
                const resp = await fetch(`${API_URL}/api/configuracao/ativo`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ ativo: sym, stop_loss_pct: sl, take_profit_pct: tp, lote: lote, cooldown_s: cool }),
                });
                const ok = resp.ok;
                if (ok) adicionarLog("ROBÔ", `${sym}: risco salvo SL=${sl}% TP=${tp}% lote=${lote} cool=${cool}s`);
                if (btn) {
                    btn.innerText = ok ? "✓ Salvo" : "Erro";
                    setTimeout(() => { btn.disabled = false; btn.innerText = txtOrig; }, 1400);
                }
                if (ok) carregarConfiguracaoAtivos();
            } catch (e) {
                if (btn) { btn.innerText = "Erro"; setTimeout(() => { btn.disabled = false; btn.innerText = txtOrig; }, 1400); }
            }
        }
        async function alternarControleConfigAtivo(sym, acao) {
            try {
                await fetch(`${API_URL}/api/controle/ativo`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ ativo: sym, acao: acao }),
                });
                controleAtivos[sym] = acao === "pause" ? "PAUSE" : "PLAY";
                carregarConfiguracaoAtivos();
            } catch (e) {}
        }
        function mostrarAbaOps(filtro) {
            abaOpsAtual = filtro || "TODAS";
            renderizarFiltrosOps();
            carregarOperacoes();
        }
        let fonteOpsAtual = "mt5";
        let filtrosEfiSelecionados = new Set();
        function badgeOrigemOperacao(orig) {
            const u = String(orig || "").toUpperCase();
            if (u === "GIRO") return `<span class="px-1.5 py-0.5 rounded text-[10px] font-bold bg-sky-500/20 text-sky-300">GIRO</span>`;
            if (u === "MACD" || u === "MACD_ZERO") return `<span class="px-1.5 py-0.5 rounded text-[10px] font-bold bg-amber-500/20 text-amber-300">MACD</span>`;
            if (u === "MANUAL") return `<span class="px-1.5 py-0.5 rounded text-[10px] font-bold bg-fuchsia-500/20 text-fuchsia-300">MANUAL</span>`;
            return `<span class="px-1.5 py-0.5 rounded text-[10px] font-bold bg-emerald-500/20 text-emerald-300">TELE</span>`;
        }
        function definirFonteOps(fonte) {
            fonteOpsAtual = fonte === "decisoes" ? "decisoes" : "mt5";
            const bMt5 = document.getElementById("btn-ops-fonte-mt5");
            const bSim = document.getElementById("btn-ops-fonte-sim");
            const onCls = "px-2 py-0.5 rounded font-semibold bg-[#00c805] text-black cursor-pointer";
            const offCls = "px-2 py-0.5 rounded font-semibold text-[#9aa0a6] hover:text-white cursor-pointer";
            if (bMt5) bMt5.className = fonteOpsAtual === "mt5" ? onCls : offCls;
            if (bSim) bSim.className = fonteOpsAtual === "decisoes" ? onCls : offCls;
            if (ultimasOperacoes) renderizarOperacoes(ultimasOperacoes);
        }
        function renderizarFiltrosOps() {
            const caixa = document.getElementById("ops-filtros");
            if (!caixa) return;
            const decisoes = (ultimasOperacoes && ultimasOperacoes.decisoes) || [];
            const negMt5 = (mt5Dados && mt5Dados.dia && Array.isArray(mt5Dados.dia.negocios)) ? mt5Dados.dia.negocios : [];
            const comDados = [
                ...decisoes.map((d) => String(d.ativo || "").toUpperCase()),
                ...negMt5.map((n) => String(n.ativo || "").toUpperCase()),
            ].filter(Boolean);
            const ativos = Array.from(new Set([...ativosConhecidos, ...comDados]));
            if (abaOpsAtual !== "TODAS" && !ativos.includes(abaOpsAtual)) ativos.push(abaOpsAtual);
            const criar = (rotulo, chave) => {
                const btn = document.createElement("button");
                btn.id = `ops-tab-${chave}`;
                btn.innerText = rotulo;
                btn.onclick = () => mostrarAbaOps(chave);
                btn.className = chave === abaOpsAtual
                    ? "px-3 py-1.5 rounded-lg text-xs font-semibold bg-[#00c805] text-black cursor-pointer"
                    : "px-3 py-1.5 rounded-lg text-xs font-semibold bg-[#2a2a2a] text-[#9aa0a6] hover:bg-[#3a3a3a] cursor-pointer";
                return btn;
            };
            caixa.innerHTML = "";
            caixa.appendChild(criar("Todas", "TODAS"));
            ativos.forEach((ativo) => caixa.appendChild(criar(ativo, ativo)));
        }
        async function carregarOperacoes() {
            const status = document.getElementById("ops-status");
            try {
                const filtro = abaOpsAtual !== "TODAS" ? `&ativo=${encodeURIComponent(abaOpsAtual)}` : "";
                const janelaEl = document.getElementById("ops-janela");
                const janelaVal = janelaEl ? janelaEl.value : "100";
                const limitMt5 = (janelaVal === "100" || janelaVal === "250") ? Number(janelaVal) : (janelaVal === "0" ? 0 : 500);
                const resposta = await fetch(`${API_URL}/api/operacoes?limit=100&limit_mt5=${limitMt5}${filtro}`);
                if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
                const dados = await resposta.json();
                ultimasOperacoes = dados;
                posicoesSimuladas = dados.abertas || {};
                renderizarFiltrosOps();
                renderizarOperacoes(dados);
                renderizarPosicoesSimuladas(posicoesSimuladas);
                if (dados.mt5_posicoes) { mt5Dados = dados.mt5_posicoes; renderizarMt5Posicoes(mt5Dados); }
                if (dados.giro !== undefined) renderizarGiro(dados.giro);
                atualizarPnlTopo();
            } catch (erro) {
                if (status) { status.innerText = "ERRO"; status.className = "text-xs font-bold px-2 py-1 rounded bg-[#ff3b30]/20 text-[#ff3b30]"; }
                adicionarLog("API", `falha ao ler /api/operacoes: ${erro.message}`);
            }
        }

        async function carregarAlertas() {
            const status = document.getElementById("alertas-status");
            const lista = document.getElementById("alertas-lista");
            if (!lista) return;
            try {
                const resposta = await fetch(`${API_URL}/api/alertas`);
                if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
                const dados = await resposta.json();
                const alertas = dados.alertas || [];
                if (status) {
                    status.innerText = alertas.length ? `${alertas.length} alerta(s)` : "OK";
                    status.className = alertas.some(a => a.tipo === "ALERT")
                        ? "text-xs font-bold px-2 py-1 rounded bg-[#ff3b30]/20 text-[#ff3b30]"
                        : "text-xs font-bold px-2 py-1 rounded bg-[#00c805]/20 text-[#00c805]";
                }
                if (!alertas.length) {
                    lista.innerHTML = '<div class="text-[#9aa0a6]">Nenhum alerta em aberto. Sistema operando dentro dos parâmetros.</div>';
                    return;
                }
                lista.innerHTML = alertas.map((a) => {
                    const cor = a.tipo === "ALERT" ? "text-[#ff3b30]" : a.tipo === "STAT" ? "text-[#1e88e5]" : "text-[#9aa0a6]";
                    const icone = a.tipo === "ALERT" ? "⚠" : a.tipo === "STAT" ? "📊" : "ℹ";
                    return `<div class="flex items-start gap-2 ${cor}"><span>${icone}</span><span>${a.mensagem}</span></div>`;
                }).join("");
            } catch (erro) {
                if (status) { status.innerText = "ERRO"; status.className = "text-xs font-bold px-2 py-1 rounded bg-[#ff3b30]/20 text-[#ff3b30]"; }
                lista.innerHTML = `<div class="text-[#ff3b30]">Falha ao ler /api/alertas: ${erro.message}</div>`;
                            }
        }
        async function reiniciarExecutor() {
            const botao = document.querySelector('button[onclick="reiniciarExecutor()"]');
            if (botao) { botao.classList.add("btn-loading"); botao.disabled = true; botao.innerText = "Reiniciando..."; }
            try {
                const resposta = await fetch(`${API_URL}/api/controle/executor/restart`, { method: "POST" });
                const dados = await resposta.json();
                if (botao) { botao.classList.remove("btn-loading"); botao.classList.add("btn-ok"); botao.innerText = "Executor Rodando"; setTimeout(() => { botao.classList.remove("btn-ok"); botao.classList.remove("btn-loading"); botao.disabled = false; botao.innerText = "Reiniciar Executor"; }, 2000); }
            } catch (erro) {
                if (botao) { botao.classList.remove("btn-loading"); botao.classList.add("btn-erro"); botao.innerText = "Falhou"; setTimeout(() => { botao.classList.remove("btn-erro"); botao.classList.remove("btn-loading"); botao.disabled = false; botao.innerText = "Reiniciar Executor"; }, 1800); }
            }
        }
        function formatarPontosOperacao(entrada, saida, lado, ativo) {
            const ent = Number(entrada);
            const sai = Number(saida);
            if (!Number.isFinite(ent) || !Number.isFinite(sai) || ent <= 0 || sai <= 0) {
                return { texto: "--", classe: "text-slate-400" };
            }
            const sinal = String(lado || "").toUpperCase() === "VENDA" ? -1 : 1;
            const pts = (sai - ent) * sinal;
            const casas = casasDecimais(ent, ativo);
            const absTxt = formatarNumero(Math.abs(pts), casas);
            if (pts > 0) return { texto: `+${absTxt}`, classe: "text-[#00c805]" };
            if (pts < 0) return { texto: `-${absTxt}`, classe: "text-[#ff3b30]" };
            return { texto: absTxt, classe: "text-slate-300" };
        }

        function renderizarOperacoes(dados) {
            const tbody = document.getElementById("ops-tabela");
            if (!tbody) return;
            const status = document.getElementById("ops-status");
            const mt5Ref = (dados && dados.mt5_posicoes) ? dados.mt5_posicoes : mt5Dados;
            const diaMt5 = (mt5Ref && mt5Ref.dia && typeof mt5Ref.dia === "object") ? mt5Ref.dia : null;

            if (fonteOpsAtual === "mt5" && diaMt5 && Array.isArray(diaMt5.negocios)) {
                const moedaMt5 = String(mt5Ref.moeda || moedaPerfil()).toUpperCase();
                let lista = diaMt5.negocios.slice().reverse();
                if (abaOpsAtual !== "TODAS") {
                    lista = lista.filter((n) => String(n.ativo || "").toUpperCase() === abaOpsAtual);
                }
                const totalBase = Number(diaMt5.total_negocios_dia || lista.length);
                const janelaEl = document.getElementById("ops-janela");
                const janelaVal = janelaEl ? janelaEl.value : "100";
                if (janelaVal === "2h" || janelaVal === "6h") {
                    const horas = janelaVal === "2h" ? 2 : 6;
                    const corteMs = Date.now() - horas * 3600 * 1000;
                    lista = lista.filter((n) => {
                        const t = Date.parse(n.ts || "");
                        return !Number.isNaN(t) && t >= corteMs;
                    });
                } else if (janelaVal === "100" || janelaVal === "250") {
                    const lim = Number(janelaVal);
                    if (lista.length > lim) lista = lista.slice(0, lim);
                }
                const soma = abaOpsAtual === "TODAS"
                    ? (Number(diaMt5.realizado) || 0)
                    : Number(((diaMt5.por_ativo || {})[abaOpsAtual] || {}).realizado || 0);
                if (status) {
                    const txtCont = totalBase > lista.length ? `${lista.length} de ${totalBase}` : `${lista.length}`;
                    status.innerText = `${txtCont} negócio(s) MT5 • Real ${formatarMoeda(soma, 2, moedaMt5)}${abaOpsAtual !== "TODAS" ? " • " + abaOpsAtual : ""}`;
                    status.className = `text-xs font-bold px-2 py-1 rounded ${soma >= 0 ? "bg-[#00c805]/20 text-[#00c805]" : "bg-[#ff3b30]/20 text-[#ff3b30]"}`;
                }
                if (!lista.length) {
                    tbody.innerHTML = "<tr><td colspan='9' class='py-4 text-center text-[#9aa0a6]'>Nenhum negócio fechado no MT5 hoje para este filtro.</td></tr>";
                    return;
                }
                tbody.innerHTML = lista.map((n) => {
                    const pnl = Number(n.liquido) || 0;
                    const pnlCls = pnl > 0 ? "text-[#00c805]" : pnl < 0 ? "text-[#ff3b30]" : "text-slate-300";
                    const ladoCls = n.lado === "COMPRA" ? "text-[#00c805]" : "text-[#ff3b30]";
                    const resCls = n.resultado === "ACERTO" ? "text-[#00c805]" : n.resultado === "ERRO" ? "text-[#ff3b30]" : "text-slate-400";
                    const ptsInfo = formatarPontosOperacao(n.preco_entrada, n.preco_saida, n.lado, n.ativo);
                    return `<tr class="border-b border-[#2a2a2a]/60">
                        <td class="py-2 pr-3">${horaDe(n.ts)}</td>
                        <td class="py-2 pr-3 font-bold text-white">${n.ativo || "--"}</td>
                        <td class="py-2 pr-3 ${ladoCls}">${n.lado || "--"}</td>
                        <td class="py-2 pr-3">${badgeOrigemOperacao(n.origem)} <span class="text-[10px] text-[#9aa0a6] ml-1">${formatarNumero(Number(n.lote) || 0, 2)}</span></td>
                        <td class="py-2 pr-3 ${resCls}">${n.resultado || "--"}</td>
                        <td class="py-2 pr-3 text-right font-bold ${pnlCls}">${formatarMoeda(pnl, 2, moedaMt5)}</td>
                        <td class="py-2 pr-3 text-right">${n.preco_entrada ? formatarPreco(n.preco_entrada, n.ativo) : "--"}</td>
                        <td class="py-2 pr-3 text-right">${n.preco_saida ? formatarPreco(n.preco_saida, n.ativo) : "--"}</td>
                        <td class="py-2 text-right font-bold ${ptsInfo.classe}">${ptsInfo.texto}</td>
                    </tr>`;
                }).join("");
                return;
            }

            let decisoes = (dados.decisoes || []).slice().reverse();
            if (abaOpsAtual !== "TODAS") decisoes = decisoes.filter((d) => (d.ativo || "").toUpperCase() === abaOpsAtual);
            if (status) { status.innerText = `${decisoes.length} decisões${abaOpsAtual !== "TODAS" ? " • " + abaOpsAtual : ""}`; status.className = "text-xs font-bold px-2 py-1 rounded bg-[#00c805]/20 text-[#00c805]"; }
            if (!decisoes.length) {
                tbody.innerHTML = "<tr><td colspan='9' class='py-4 text-center text-[#9aa0a6]'>Sem decisões registradas para este ativo.</td></tr>";
            } else {
                tbody.innerHTML = decisoes.map((d) => {
                    const hora = horaDe(d.ts);
                    const lado = d.lado || "--";
                    const origemDec = String(d.origem || "").toUpperCase();
                    const ehMacdDec = origemDec === "MACD_ZERO" || origemDec === "MACD" || d.motivo === "macd_zero";
                    const decisao = ehMacdDec
                        ? `${badgeOrigemOperacao("MACD")} ${d.motivo || "ENTRADA"}`
                        : (d.decisao || "--");
                    const resultado = d.resultado || "--";
                    const pnl = pnlUsdDaDecisao(d);
                    const pnlTxt = pnl === null ? "--" : formatarMoeda(pnl, 2, moedaDoAtivo(d.ativo));
                    const pnlCls = pnl === null ? "text-slate-300" : (pnl > 0 ? "text-[#00c805]" : pnl < 0 ? "text-[#ff3b30]" : "text-slate-300");
                    const ptsInfo = formatarPontosOperacao(d.preco_entrada, d.preco_saida, d.lado, d.ativo);
                    return `<tr class="border-b border-[#2a2a2a]/60">
                        <td class="py-2 pr-3">${hora}</td>
                        <td class="py-2 pr-3">${d.ativo || "--"}</td>
                        <td class="py-2 pr-3">${lado}</td>
                        <td class="py-2 pr-3">${decisao}</td>
                        <td class="py-2 pr-3">${resultado}</td>
                        <td class="py-2 pr-3 text-right ${pnlCls}">${pnlTxt}</td>
                        <td class="py-2 pr-3 text-right">${formatarPreco(d.preco_entrada)}</td>
                        <td class="py-2 pr-3 text-right">${formatarPreco(d.preco_saida)}</td>
                        <td class="py-2 text-right font-bold ${ptsInfo.classe}">${ptsInfo.texto}</td>
                    </tr>`;
                }).join("");
            }
        }

        // Montante em USD das posicoes reais do MT5 (lucro + swap).
        function renderizarMt5Posicoes(mt5) {
            const caixa = document.getElementById("ops-mt5");
            if (!caixa) return;
            if (!mt5) {
                caixa.innerHTML = '<span class="text-[#9aa0a6]">Sem leitura do MT5. O executor precisa estar rodando no Windows com o terminal aberto.</span>';
                return;
            }
            const pos = Array.isArray(mt5.posicoes) ? mt5.posicoes : [];
            const moedaMt5 = String(mt5.moeda || moedaPerfil()).toUpperCase();
            const simbMt5 = simboloMoeda(moedaMt5);
            const cab = `<div class="text-[11px] text-[#9aa0a6] mb-2">Conta ${mt5.conta ?? "--"} • ${moedaMt5} • saldo ${simbMt5} ${formatarNumero(Number(mt5.saldo), 2)} • equity ${simbMt5} ${formatarNumero(Number(mt5.equity), 2)} • ${pos.length} posição(ões) • atualizado ${horaDe(mt5.atualizado_em)}</div>`;
            if (!pos.length) {
                caixa.innerHTML = cab + '<div class="text-[#9aa0a6]">Nenhuma posição real aberta no MT5.</div>';
                return;
            }
            const linhas = pos.map((p) => {
                const pnl = (Number(p.lucro_usd) || 0) + (Number(p.swap_usd) || 0);
                const cls = pnl > 0 ? "text-[#00c805]" : pnl < 0 ? "text-[#ff3b30]" : "text-slate-300";
                const ladoCls = p.lado === "COMPRA" ? "text-[#00c805]" : "text-[#ff3b30]";
                const orig = p.origem || ((Number(p.magic || 0) >= 20500000 || String(p.comentario || "").toLowerCase().includes("giro")) ? "GIRO" : (Number(p.magic || 0) > 0 ? "TELEMETRIA" : "MANUAL"));
                return `<tr class="border-b border-[#2a2a2a]/60">
                    <td class="py-2 pr-3">${horaDe(p.aberto_em ? new Date(p.aberto_em * 1000).toISOString() : null)}</td>
                    <td class="py-2 pr-3 font-bold text-white">${p.ativo || p.simbolo || "--"}</td>
                    <td class="py-2 pr-3">${badgeOrigemOperacao(orig)}</td>
                    <td class="py-2 pr-3 ${ladoCls}">${p.lado || "--"}</td>
                    <td class="py-2 pr-3 text-right">${formatarNumero(Number(p.lote), 2)}</td>
                    <td class="py-2 pr-3 text-right">${formatarPreco(Number(p.preco_entrada), p.ativo || p.simbolo)}</td>
                    <td class="py-2 pr-3 text-right">${formatarPreco(Number(p.preco_atual), p.ativo || p.simbolo)}</td>
                    <td class="py-2 pr-3 text-right">${formatarPreco(Number(p.stop), p.ativo || p.simbolo)}</td>
                    <td class="py-2 pr-3 text-right">${formatarPreco(Number(p.alvo), p.ativo || p.simbolo)}</td>
                    <td class="py-2 pr-3 text-right ${cls}">${formatarMoeda(pnl, 2, moedaMt5)}</td>
                    <td class="py-2 text-right text-[#9aa0a6]">#${p.ticket ?? "--"}</td>
                </tr>`;
            }).join("");
            caixa.innerHTML = cab + `<div class="overflow-x-auto"><table class="w-full text-xs font-mono">
                <thead class="text-[#9aa0a6] border-b border-[#2a2a2a]">
                    <tr>
                        <th class="text-left py-2 pr-3">Hora</th>
                        <th class="text-left py-2 pr-3">Ativo</th>
                        <th class="text-left py-2 pr-3">Origem</th>
                        <th class="text-left py-2 pr-3">Lado</th>
                        <th class="text-right py-2 pr-3">Lote</th>
                        <th class="text-right py-2 pr-3">Entrada</th>
                        <th class="text-right py-2 pr-3">Atual</th>
                        <th class="text-right py-2 pr-3">Stop</th>
                        <th class="text-right py-2 pr-3">Alvo</th>
                        <th class="text-right py-2 pr-3">PnL (${moedaMt5})</th>
                        <th class="text-right py-2">Ticket</th>
                    </tr>
                </thead>
                <tbody>${linhas}</tbody>
            </table></div>`;
        }

        function renderizarGiro(giro) {
            const caixa = document.getElementById("giro-renko");
            const status = document.getElementById("giro-status");
            if (!caixa) return;
            giroDados = giro || null;
            if (!document.getElementById("view-camadas")?.classList.contains("hidden")) {
                renderizarCamadas();
            }
            if (!giro) {
                if (status) status.innerText = "SEM DADOS";
                caixa.innerText = "Sem estado em b3:executor:giro. O executor precisa estar rodando com o giro ativo.";
                return;
            }
            const cfg = giro.config || {};
            const stats = giro.stats || {};
            const ativos = giro.ativos || {};
            const ehHedgeB3 = (giro.modo || cfg.modo) === "hedge_b3";
            const moedaGiro = String(giro.moeda || moedaPerfil()).toUpperCase();
            const ehGiroB3 = moedaGiro === "BRL";
            const pnl = Number(stats.pnl_usd_total) || 0;
            const fmtGiro = (v, m = moedaGiro) => formatarMoeda(v, 2, m);
            if (ehHedgeB3) {
                const tituloHedge = ehGiroB3 ? "HEDGE B3" : "HEDGE FOREX";
                if (status) {
                    status.innerText = giro.ativo === false ? "DESLIGADO" : `${tituloHedge} • ${stats.acertos || 0} TPs • ${fmtGiro(pnl)}`;
                    status.className = `text-xs font-bold px-2 py-1 rounded ${pnl >= 0 ? "bg-[#00c805]/20 text-[#00c805]" : "bg-[#ff3b30]/20 text-[#ff3b30]"}`;
                }
                const detalheMercado = ehGiroB3
                    ? `WIN ${cfg.hedge_brick_win || 50} pts / gain ${cfg.hedge_gain_win || 50} • WDO ${cfg.hedge_brick_wdo || 2} pts / gain ${cfg.hedge_gain_wdo || 2}`
                    : `Moeda USD • espaço ${cfg.hedge_espaco_bricks || 2}× bloco`;
                const cabH = `<div class="text-[11px] text-[#9aa0a6] mb-1.5">Modo <span class="text-white font-semibold">GIRO ${tituloHedge}</span> • ${detalheMercado} • máx/lado ${cfg.hedge_max_por_lado || 5} • atualizado ${horaDe(giro.atualizado_em)}</div>`;
                const resH = `<div class="text-[11px] text-[#9aa0a6] mb-3">Tijolos ${stats.tijolos || 0} • Entradas ${stats.blocos || 0} • TPs ${stats.acertos || 0} • Zeragens (~0) ${stats.zeragens_zero || 0} • Bloq. Exaustão <span class="text-fuchsia-300 font-semibold">${stats.bloqueios_exaustao || 0}</span> • PnL Total <span class="${pnl >= 0 ? "text-[#00c805]" : "text-[#ff3b30]"} font-bold">${fmtGiro(pnl)}</span> (${formatarNumero(Number(stats.pnl_pontos_total) || 0, ehGiroB3 ? 1 : 4)} pts)</div>`;
                const linhasH = Object.keys(ativos).sort().map((ativo) => {
                    const a = ativos[ativo] || {};
                    const renko = a.renko || {};
                    const h = a.hedge || {};
                    const moedaAt = String(h.moeda || moedaDoAtivo(ativo)).toUpperCase();
                    const ehAtB3 = moedaAt === "BRL";
                    const casasPts = ehAtB3 ? 1 : (Number(h.tick || 0) < 0.01 ? 5 : 2);
                    const abertas = Array.isArray(h.abertas) ? h.abertas : [];
                    const pend = h.pendente;
                    const badge = h.houve_hedge
                        ? `<span class="px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-300 text-[10px] font-bold">HEDGEADO</span>`
                        : (abertas.length ? `<span class="px-1.5 py-0.5 rounded bg-sky-500/20 text-sky-300 text-[10px] font-bold">ABERTO</span>` : `<span class="text-[#9aa0a6]">AGUARDANDO</span>`);
                    const pernasHtml = abertas.length ? abertas.map((p) => {
                        const cls = p.lado === "COMPRA" ? "text-[#00c805]" : "text-[#ff3b30]";
                        const pVal = Number(p.pnl_brl) || 0;
                        return `<div><span class="${cls} font-bold">${p.lado}</span> @ ${formatarPreco(Number(p.preco_entrada), ativo)} → TP ${formatarPreco(Number(p.preco_alvo), ativo)} <span class="text-[#9aa0a6]">(sem stop)</span> • <span class="${pVal >= 0 ? "text-[#00c805]" : "text-[#ff3b30]"}">${formatarNumero(Number(p.pnl_pts) || 0, casasPts)} pts (${fmtGiro(pVal, moedaAt)})</span></div>`;
                    }).join("") : `<div class="text-[#9aa0a6]">sem perna aberta</div>`;
                    const maxL = h.max_por_lado || cfg.hedge_max_por_lado || 5;
                    const pmParts = [];
                    if (Number(h.qtd_compra) > 0 && isFinite(Number(h.pm_compra))) {
                        pmParts.push(`<span class="text-sky-300">PM C (${h.qtd_compra}/${maxL}): ${formatarPreco(Number(h.pm_compra), ativo)} (${fmtGiro(Number(h.pnl_compra_brl) || 0, moedaAt)})</span>`);
                    }
                    if (Number(h.qtd_venda) > 0 && isFinite(Number(h.pm_venda))) {
                        pmParts.push(`<span class="text-orange-300">PM V (${h.qtd_venda}/${maxL}): ${formatarPreco(Number(h.pm_venda), ativo)} (${fmtGiro(Number(h.pnl_venda_brl) || 0, moedaAt)})</span>`);
                    }
                    const pmHtml = pmParts.length ? `<div class="text-[11px] mt-1 font-semibold">${pmParts.join(" · ")}</div>` : "";
                    const exParts = [];
                    if (isFinite(Number(h.faixa_fundo)) && isFinite(Number(h.faixa_topo)) && isFinite(Number(h.pos_faixa_pct))) {
                        const posPct = Number(h.pos_faixa_pct);
                        const posCls = posPct >= 75 ? "text-fuchsia-300 font-bold" : (posPct <= 25 ? "text-cyan-300 font-bold" : "text-[#9aa0a6]");
                        const zonaTxt = posPct >= 75 ? "TOPO" : (posPct <= 25 ? "FUNDO" : "MEIO");
                        exParts.push(`<span class="text-[10px] ${posCls}">Faixa 20m: ${formatarPreco(Number(h.faixa_fundo), ativo)}–${formatarPreco(Number(h.faixa_topo), ativo)} (${zonaTxt} ${formatarNumero(posPct, 0)}%)</span>`);
                    }
                    if (h.zona_topo && isFinite(Number(h.zona_topo.preco))) {
                        exParts.push(`<span class="px-1.5 py-0.5 rounded bg-fuchsia-500/20 text-fuchsia-300 text-[10px] font-bold">TOPO BLOQ C @ ${formatarPreco(Number(h.zona_topo.preco), ativo)}</span>`);
                    }
                    if (h.zona_fundo && isFinite(Number(h.zona_fundo.preco))) {
                        exParts.push(`<span class="px-1.5 py-0.5 rounded bg-cyan-500/20 text-cyan-300 text-[10px] font-bold">FUNDO BLOQ V @ ${formatarPreco(Number(h.zona_fundo.preco), ativo)}</span>`);
                    }
                    const blqC = Number(h.bloqueios_exaustao_compra) || 0;
                    const blqV = Number(h.bloqueios_exaustao_venda) || 0;
                    if (blqC || blqV) {
                        exParts.push(`<span class="text-[10px] text-[#9aa0a6]">Bloq C:${blqC} / V:${blqV}</span>`);
                    }
                    const exHtml = exParts.length ? `<div class="flex flex-wrap items-center gap-1.5 mt-1">${exParts.join("")}</div>` : "";
                    const pendHtml = pend
                        ? `<div class="text-[11px] text-sky-300 mt-1">Limite ${pend.lado} @ ${formatarPreco(Number(pend.preco), ativo)} → TP ${formatarPreco(Number(pend.preco_alvo), ativo)}</div>`
                        : "";
                    const cicloPts = Number(h.pnl_ciclo_pts) || 0;
                    const cicloVal = Number(h.pnl_ciclo_brl) || 0;
                    const totVal = Number(h.pnl_total_brl) || 0;
                    const blocoTxt = ehAtB3 ? `bloco ${h.brick || "--"} pts` : `bloco ${h.brick || "--"}`;
                    return `<tr class="border-b border-[#2a2a2a]/60">
                        <td class="py-2 pr-3 font-bold text-white align-top">${ativo}<div class="text-[10px] text-[#9aa0a6] font-normal">${blocoTxt}</div></td>
                        <td class="py-2 pr-3 align-top">${badge}<div class="text-[11px] text-[#9aa0a6] mt-0.5">${renko.direcao || "--"} · ${formatarPreco(Number(renko.preco_base), ativo)}</div></td>
                        <td class="py-2 pr-3 align-top">${pernasHtml}${pmHtml}${exHtml}${pendHtml}</td>
                        <td class="py-2 pr-3 align-top">Real: ${formatarNumero(Number(h.realizado_ciclo_pts) || 0, casasPts)} pts<br>Flut: ${formatarNumero(Number(h.flutuante_pts) || 0, casasPts)} pts<br><span class="${cicloPts >= 0 ? "text-[#00c805]" : "text-amber-300"} font-bold">Ciclo: ${formatarNumero(cicloPts, casasPts)} pts (${fmtGiro(cicloVal, moedaAt)})</span></td>
                        <td class="py-2 align-top text-right">TPs ${h.tps || 0} · Z0 ${h.zeragens_zero || 0}<br><span class="${totVal >= 0 ? "text-[#00c805]" : "text-[#ff3b30]"} font-bold">${fmtGiro(totVal, moedaAt)}</span></td>
                    </tr>`;
                }).join("");
                if (!linhasH) {
                    const msgVazio = ehGiroB3
                        ? 'Aguardando abertura da B3 (09:00–17:15) para iniciar tijolos Renko de WING27 e WDOF27.'
                        : 'Aguardando ticks dos ativos configurados no Giro Hedge Forex (USD).';
                    caixa.innerHTML = cabH + resH + `<div class="text-[#9aa0a6]">${msgVazio}</div>`;
                    return;
                }
                caixa.innerHTML = cabH + resH + `<div class="overflow-x-auto"><table class="w-full text-xs font-mono">
                    <thead class="text-[#9aa0a6] border-b border-[#2a2a2a]">
                        <tr><th class="text-left py-2 pr-3">Ativo</th><th class="text-left py-2 pr-3">Estado</th><th class="text-left py-2 pr-3">Pernas &amp; Ordem Limite</th><th class="text-left py-2 pr-3">Ciclo Hedge</th><th class="text-right py-2">Acumulado</th></tr>
                    </thead>
                    <tbody>${linhasH}</tbody>
                </table></div>`;
                return;
            }
            if (status) {
                status.innerText = giro.ativo === false ? "DESLIGADO" : `${stats.giros || 0} giro(s) • ${formatarMoeda(pnl, 2, moedaGiro)}`;
                status.className = `text-xs font-bold px-2 py-1 rounded ${giro.ativo === false ? "bg-[#2a2a2a] text-[#9aa0a6]" : "bg-[#00c805]/20 text-[#00c805]"}`;
            }
            const cab = `<div class="text-[11px] text-[#9aa0a6] mb-2">Tijolo ${formatarNumero(Number(cfg.brick_pontos) || 0, 0)} pts • ${cfg.blocos || 0} blocos a cada ${formatarNumero(Number(cfg.espaco_pontos) || 0, 0)} pts • alvo ${formatarNumero(Number(cfg.alvo_pontos) || 0, 0)} pts • stop ${formatarNumero(Number(cfg.stop_pontos) || 0, 0)} pts • lote ${formatarNumero(Number(cfg.lote) || 0, 2)} • atualizado ${horaDe(giro.atualizado_em)}</div>`;
            const resumo = `<div class="text-[11px] text-[#9aa0a6] mb-3">Sinais ${stats.sinais || 0} • blocos ${stats.blocos || 0} • acertos ${stats.acertos || 0} • erros ${stats.erros || 0} • expirados ${stats.expirados || 0} • cancelados ${stats.cancelados || 0} • PnL ${formatarMoeda(pnl, 2, moedaGiro)} (${formatarNumero(Number(stats.pnl_pontos_total) || 0, 1)} pts)</div>`;
            const linhasAtivos = Object.keys(ativos).sort().map((ativo) => {
                const a = ativos[ativo] || {};
                const renko = a.renko || {};
                const giroAtivo = a.giro;
                const sinal = a.ultimo_sinal ? `${a.ultimo_sinal.lado} @ ${formatarPreco(Number(a.ultimo_sinal.preco))}` : "--";
                if (!giroAtivo) {
                    return `<tr class="border-b border-[#2a2a2a]/60">
                        <td class="py-2 pr-3 font-bold text-white">${ativo}</td>
                        <td class="py-2 pr-3">${renko.direcao || "--"}</td>
                        <td class="py-2 pr-3">${formatarPreco(Number(renko.preco_base))}</td>
                        <td class="py-2 pr-3">${sinal}</td>
                        <td class="py-2" colspan="5">sem giro aberto</td>
                    </tr>`;
                }
                const blocos = Array.isArray(giroAtivo.blocos) ? giroAtivo.blocos : [];
                const detalhes = blocos.map((b) => {
                    const stt = b.status || "--";
                    const cls = stt === "ABERTO" ? "text-amber-300" : stt === "PENDENTE" ? "text-slate-300" : (b.resultado === "ACERTO" ? "text-[#00c805]" : b.resultado === "ERRO" ? "text-[#ff3b30]" : "text-[#9aa0a6]");
                    const pnlB = Number(b.pnl_usd) || 0;
                    return `<div class="${cls}">B${(Number(b.indice) || 0) + 1} ${stt} • limit ${formatarPreco(Number(b.preco_limit), ativo)} • alvo ${formatarPreco(Number(b.preco_alvo), ativo)} • stop ${formatarPreco(Number(b.preco_stop), ativo)}${b.preco_entrada ? ` • entrada ${formatarPreco(Number(b.preco_entrada), ativo)}` : ""}${b.preco_saida ? ` • saída ${formatarPreco(Number(b.preco_saida), ativo)}` : ""}${b.resultado ? ` • ${b.resultado} ${formatarMoeda(pnlB, 2, moedaDoAtivo(ativo))}` : ""}</div>`;
                }).join("");
                const ladoCls = giroAtivo.lado === "COMPRA" ? "text-[#00c805]" : "text-[#ff3b30]";
                return `<tr class="border-b border-[#2a2a2a]/60">
                    <td class="py-2 pr-3 font-bold text-white align-top">${ativo}</td>
                    <td class="py-2 pr-3 ${ladoCls} align-top">${giroAtivo.lado || "--"}</td>
                    <td class="py-2 pr-3 align-top">${formatarPreco(Number(a.preco))}</td>
                    <td class="py-2 pr-3 align-top">sinal ${formatarPreco(Number(giroAtivo.preco_sinal))}</td>
                    <td class="py-2" colspan="5">${detalhes}</td>
                </tr>`;
            }).join("");
            if (!linhasAtivos) {
                caixa.innerHTML = cab + resumo + '<div class="text-[#9aa0a6]">Nenhum ativo recebeu telemetria ainda.</div>';
                return;
            }
            caixa.innerHTML = cab + resumo + `<div class="overflow-x-auto"><table class="w-full text-xs font-mono">
                <thead class="text-[#9aa0a6] border-b border-[#2a2a2a]">
                    <tr><th class="text-left py-2 pr-3">Ativo</th><th class="text-left py-2 pr-3">Giro</th><th class="text-left py-2 pr-3">Preço</th><th class="text-left py-2 pr-3">Sinal</th><th class="text-left py-2">Blocos</th></tr>
                </thead>
                <tbody>${linhasAtivos}</tbody>
            </table></div>`;
        }

        function renderizarPosicoesSimuladas(abertas) {
            const caixa = document.getElementById("ops-abertas");
            if (!caixa) return;
            const chaves = Object.keys(abertas || {});
            if (!chaves.length) {
                caixa.innerText = "Nenhuma posição aberta no executor.";
                return;
            }
            const reais = new Set(((mt5Dados && mt5Dados.posicoes) || []).map((p) => String(p.ativo || p.simbolo || "").toUpperCase()));
            const linhas = chaves.map((ativo) => {
                const p = abertas[ativo] || {};
                const noMt5 = reais.has(String(ativo).toUpperCase());
                const aviso = (String(ativo).toUpperCase() === "BTCUSD") ? "simulado (sem MT5)" : (noMt5 ? "no MT5" : "sem posição no MT5");
                return `<tr class="border-b border-[#2a2a2a]/60">
                    <td class="py-2 pr-3 font-bold text-white">${ativo}</td>
                    <td class="py-2 pr-3">${p.lado || "--"}</td>
                    <td class="py-2 pr-3">${p.aberto_em ? horaDe(p.aberto_em) : "--"}</td>
                    <td class="py-2 pr-3 text-right">${formatarPreco(Number(p.preco_entrada))}</td>
                    <td class="py-2 pr-3 text-right">${formatarPreco(Number(p.preco_ultimo))}</td>
                    <td class="py-2 pr-3 text-right">${formatarPreco(Number(p.stop))}</td>
                    <td class="py-2 pr-3 text-right">${formatarPreco(Number(p.alvo))}</td>
                    <td class="py-2 text-right text-[#9aa0a6]">${aviso}</td>
                </tr>`;
            }).join("");
            caixa.innerHTML = `<div class="overflow-x-auto"><table class="w-full text-xs font-mono">
                <thead class="text-[#9aa0a6] border-b border-[#2a2a2a]">
                    <tr>
                        <th class="text-left py-2 pr-3">Ativo</th>
                        <th class="text-left py-2 pr-3">Lado</th>
                        <th class="text-left py-2 pr-3">Aberto</th>
                        <th class="text-right py-2 pr-3">Entrada</th>
                        <th class="text-right py-2 pr-3">Último</th>
                        <th class="text-right py-2 pr-3">Stop</th>
                        <th class="text-right py-2 pr-3">Alvo</th>
                        <th class="text-right py-2">MT5</th>
                    </tr>
                </thead>
                <tbody>${linhas}</tbody>
            </table></div>`;
        }

        // PnL em tempo real do ativo selecionado, no canto superior esquerdo e nos cards.
        const UNIDADES_CONTRATO = { USTEC: 1, US500: 1, HK50: 1, BTCUSD: 1, USDJPY: 100000, AUDJPY: 100000, CADJPY: 100000, NZDJPY: 100000, SGDJPY: 100000, EURUSD: 100000, GBPUSD: 100000, XAUUSD: 100, USDBRL: 1, AUDUSD: 100000, USDCHF: 100000, AUDCAD: 100000, USDCAD: 100000 };
        const LOTES_MT5_FRONT = { USTEC: 1.0, US500: 1.0, HK50: 1.0, BTCUSD: 0.01, USDJPY: 0.1, AUDJPY: 0.1, CADJPY: 0.1, NZDJPY: 0.1, SGDJPY: 0.1, EURUSD: 0.1, GBPUSD: 0.1, XAUUSD: 0.01, USDBRL: 1.0, AUDUSD: 0.1, USDCHF: 0.1, AUDCAD: 0.1, USDCAD: 0.1 };
        function loteFront(ativo) { return LOTES_MT5_FRONT[String(ativo || '').toUpperCase()] || 1.0; }
        // Resultado financeiro (USD no Forex, BRL na B3) de uma decisao.
        function pnlUsdDaDecisao(d) {
            if (!d) return null;
            const ativo = String(d.ativo || "").toUpperCase();
            const lote = loteFront(ativo);
            if (ehAtivoB3(ativo)) {
                const entrada = Number(d.preco_entrada) || 0;
                const saida = Number(d.preco_saida) || 0;
                const valPt = valorPontoB3(ativo);
                if (entrada > 0 && saida > 0) {
                    const s = String(d.lado || "").toUpperCase() === "COMPRA" ? 1 : -1;
                    return (saida - entrada) * s * valPt * lote;
                }
                if (typeof d.pnl_bps === "number" && entrada > 0) {
                    const deltaPts = entrada * d.pnl_bps / 10000;
                    return deltaPts * valPt * lote;
                }
                return null;
            }
            if (typeof d.pnl_usd === "number") return d.pnl_usd;
            if (typeof d.pnl_bps !== "number") return null;
            const entrada = Number(d.preco_entrada) || 0;
            const unidades = UNIDADES_CONTRATO[ativo] || 1;
            const par = /JPY$/.test(ativo) || /^USD/.test(ativo) || ativo === "AUDCAD";
            const notional = par ? unidades * lote : entrada * unidades * lote;
            return notional * d.pnl_bps / 10000;
        }
        function calcularPnlSimuladoAbertoAtivo(ativo) {
            ativo = String(ativo || "").toUpperCase();
            if (!posicoesSimuladas || !posicoesSimuladas[ativo]) return null;
            const p = posicoesSimuladas[ativo];
            const d = estado[ativo] || {};
            const preco = Number(d.last) || Number(p.preco_ultimo) || Number(p.preco_entrada) || 0;
            const entrada = Number(p.preco_entrada) || 0;
            if (!(preco > 0 && entrada > 0)) return null;
            const sinal = String(p.lado).toUpperCase() === "COMPRA" ? 1 : -1;
            if (ehAtivoB3(ativo)) {
                const pts = (preco - entrada) * sinal;
                return { valor: pts * valorPontoB3(ativo) * loteFront(ativo), pts, moeda: "BRL" };
            }
            const bruto = (preco - entrada) / entrada * 10000;
            const pnlBps = bruto * sinal;
            const unidades = UNIDADES_CONTRATO[ativo] || 1;
            const par = /JPY$/.test(ativo) || /^USD/.test(ativo) || ativo === "AUDCAD";
            const lote = loteFront(ativo);
            const notional = par ? unidades * lote : entrada * unidades * lote;
            return { valor: notional * pnlBps / 10000, pts: null, moeda: "USD" };
        }
        function calcularPnlAtivo(ativo) {
            ativo = String(ativo || "").toUpperCase();
            const moedaAt = moedaDoAtivo(ativo);
            const posReais = ((mt5Dados && mt5Dados.posicoes) || []).filter((p) => String(p.ativo || p.simbolo || "").toUpperCase() === ativo);
            if (posReais.length) {
                const pnl = posReais.reduce((s, p) => s + (Number(p.lucro_usd) || 0) + (Number(p.swap_usd) || 0), 0);
                const moedaReal = (mt5Dados && mt5Dados.moeda) ? String(mt5Dados.moeda).toUpperCase() : moedaAt;
                const fmt = formatarMoeda(pnl, 2, moedaReal);
                return {
                    texto: `PnL aberto (MT5): ${fmt}`,
                    curto: fmt,
                    classe: pnl > 0 ? "text-[#00c805]" : pnl < 0 ? "text-[#ff3b30]" : "text-slate-300",
                };
            }
            // Com Giro Hedge ativo, mostra o consolidado do ativo na moeda correta (BRL na B3, USD no Forex)
            const giroAtivo = (giroDados && giroDados.modo === "hedge_b3" && giroDados.ativos && giroDados.ativos[ativo]) ? giroDados.ativos[ativo] : null;
            if (giroAtivo && giroAtivo.hedge) {
                const h = giroAtivo.hedge;
                const moedaH = String(h.moeda || moedaAt).toUpperCase();
                const realVal = Number(h.pnl_total_brl) || 0;
                const flutVal = (Array.isArray(h.abertas) ? h.abertas : []).reduce((s, p) => s + (Number(p.pnl_brl) || 0), 0);
                const liqVal = realVal + flutVal;
                const simAberto = calcularPnlSimuladoAbertoAtivo(ativo);
                const extraSim = simAberto ? ` · Absorção aberta: ${formatarMoeda(simAberto.valor, 2, simAberto.moeda)}` : "";
                return {
                    texto: `Giro ${ativo}: Real ${formatarMoeda(realVal, 2, moedaH)} | Flut ${formatarMoeda(flutVal, 2, moedaH)} | Líq ${formatarMoeda(liqVal, 2, moedaH)}${extraSim}`,
                    curto: `Líq ${formatarMoeda(liqVal, 2, moedaH)}`,
                    classe: liqVal > 0 ? "text-[#00c805]" : liqVal < 0 ? "text-[#ff3b30]" : "text-slate-300",
                };
            }
            const sim = calcularPnlSimuladoAbertoAtivo(ativo);
            if (sim) {
                const fmt = formatarMoeda(sim.valor, 2, sim.moeda);
                const ptsTxt = (sim.pts !== null) ? ` (${sim.pts >= 0 ? "+" : ""}${formatarNumero(sim.pts, ehAtivoB3(ativo) && /^WDO/.test(ativo) ? 1 : 0)} pts)` : "";
                return {
                    texto: `PnL aberto (simulado): ${fmt}${ptsTxt}`,
                    curto: fmt,
                    classe: sim.valor > 0 ? "text-[#00c805]" : sim.valor < 0 ? "text-[#ff3b30]" : "text-slate-300",
                };
            }
            if (gainsPorAtivo[ativo] && typeof gainsPorAtivo[ativo].pnlUsd === "number") {
                const pnl = gainsPorAtivo[ativo].pnlUsd;
                const fmt = formatarMoeda(pnl, 2, moedaAt);
                return {
                    texto: `PnL realizado: ${fmt} (sem posição aberta)`,
                    curto: `realizado ${fmt}`,
                    classe: pnl > 0 ? "text-[#00c805]" : pnl < 0 ? "text-[#ff3b30]" : "text-slate-300",
                };
            }
            return { texto: "PnL do ativo: --", curto: "--", classe: "text-slate-300" };
        }
        function atualizarPlacarAcumulado() {
            const setBox = (idx, lbl, val, sub, cls = "text-white") => {
                const eL = document.getElementById(`plac-${idx}-lbl`);
                const eV = document.getElementById(`plac-${idx}-val`);
                const eS = document.getElementById(`plac-${idx}-sub`);
                if (eL) eL.innerText = lbl;
                if (eV) { eV.innerText = val; eV.className = `text-base font-mono font-bold ${cls}`; }
                if (eS) eS.innerText = sub;
            };
            const corPnl = (v) => v > 0 ? "text-[#00c805]" : v < 0 ? "text-[#ff3b30]" : "text-white";
            const sym = String(ativoSelecionado || "").toUpperCase();
            const diaMt5 = (mt5Dados && mt5Dados.dia && typeof mt5Dados.dia === "object") ? mt5Dados.dia : null;
            const dataCurta = (diaMt5 && diaMt5.data_brt) ? String(diaMt5.data_brt).split("-").reverse().slice(0, 2).join("/") : "Hoje";
            const posMt5 = (mt5Dados && Array.isArray(mt5Dados.posicoes)) ? mt5Dados.posicoes : [];
            const posAtivoMt5 = posMt5.filter((p) => String(p.ativo || p.simbolo || "").toUpperCase() === sym);
            const diaAtivoMt5 = (diaMt5 && diaMt5.por_ativo && diaMt5.por_ativo[sym]) ? diaMt5.por_ativo[sym] : null;

            if (ehPerfilB3()) {
                if (diaMt5) {
                    const realAtivo = diaAtivoMt5 ? (Number(diaAtivoMt5.realizado) || 0) : 0;
                    const wAtivo = diaAtivoMt5 ? (Number(diaAtivoMt5.wins) || 0) : 0;
                    const lAtivo = diaAtivoMt5 ? (Number(diaAtivoMt5.losses) || 0) : 0;
                    const fAtivo = diaAtivoMt5 ? (Number(diaAtivoMt5.fechados) || 0) : 0;
                    const flutAtivo = posAtivoMt5.reduce((s, p) => s + (Number(p.lucro_usd) || 0) + (Number(p.swap_usd) || 0), 0);
                    const liqAtivo = realAtivo + flutAtivo;

                    const realDia = Number(diaMt5.realizado) || 0;
                    const flutDia = Number(diaMt5.flutuante) || 0;
                    const liqDia = Number(diaMt5.liquido) || (realDia + flutDia);
                    const fDia = Number(diaMt5.fechados) || 0;
                    const wDia = Number(diaMt5.wins) || 0;
                    const lDia = Number(diaMt5.losses) || 0;

                    setBox(1, `${sym} · Realizado (${dataCurta})`, formatarBrl(realAtivo, 2), `${wAtivo}W / ${lAtivo}L · ${fAtivo} fechados (MT5)`, corPnl(realAtivo));
                    setBox(2, `${sym} · Flutuante (MT5)`, formatarBrl(flutAtivo, 2), `${posAtivoMt5.length} posição(ões) aberta(s) em ${sym}`, corPnl(flutAtivo));
                    setBox(3, `${sym} · Líquido (${dataCurta})`, formatarBrl(liqAtivo, 2), `Real ${formatarBrl(realAtivo, 2)} · Flut ${formatarBrl(flutAtivo, 2)}`, corPnl(liqAtivo));
                    setBox(4, `Total B3 · Dia (${dataCurta})`, formatarBrl(liqDia, 2), `Real ${formatarBrl(realDia, 2)} · Flut ${formatarBrl(flutDia, 2)} · ${wDia}W/${lDia}L (${fDia})`, corPnl(liqDia));
                    return;
                }

                const stats = (giroDados && giroDados.stats) ? giroDados.stats : {};
                const ativosG = (giroDados && giroDados.ativos) ? giroDados.ativos : {};

                const gAtivo = (ativosG[sym] && ativosG[sym].hedge) ? ativosG[sym].hedge : null;
                const realAtivo = gAtivo ? (Number(gAtivo.pnl_total_brl) || 0) : 0;
                const ptsAtivo = gAtivo ? (Number(gAtivo.pnl_total_pts) || 0) : 0;
                const abAtivo = (gAtivo && Array.isArray(gAtivo.abertas)) ? gAtivo.abertas : [];
                const flutAtivo = abAtivo.reduce((s, p) => s + (Number(p.pnl_brl) || 0), 0);
                const liqAtivo = realAtivo + flutAtivo;
                const tpsAtivo = gAtivo ? (gAtivo.tps || 0) : 0;
                const z0Ativo = gAtivo ? (gAtivo.zeragens_zero || 0) : 0;

                const realAbsAtivo = (gainsPorAtivo[sym] && typeof gainsPorAtivo[sym].pnlUsd === "number") ? gainsPorAtivo[sym].pnlUsd : 0;
                const simAbsAtivo = calcularPnlSimuladoAbertoAtivo(sym);
                const flutAbsAtivo = simAbsAtivo ? simAbsAtivo.valor : 0;

                const realGeral = Number(stats.pnl_usd_total) || 0;
                let flutGeral = 0;
                let nPernasGeral = 0;
                Object.values(ativosG).forEach((a) => {
                    const ab = (a && a.hedge && Array.isArray(a.hedge.abertas)) ? a.hedge.abertas : [];
                    nPernasGeral += ab.length;
                    ab.forEach((p) => { flutGeral += Number(p.pnl_brl) || 0; });
                });
                const liqGeral = realGeral + flutGeral;

                setBox(1, `Giro ${sym} · Realizado`, formatarBrl(realAtivo, 2), `${tpsAtivo} TPs · ${z0Ativo} Z0 · ${formatarNumero(ptsAtivo, 1)} pts`, corPnl(realAtivo));
                setBox(2, `Giro ${sym} · Flutuante`, formatarBrl(flutAtivo, 2), `${abAtivo.length} perna(s) aberta(s) em ${sym}`, corPnl(flutAtivo));
                setBox(3, `Giro ${sym} · Líquido`, formatarBrl(liqAtivo, 2), `Absorção ${sym}: Real ${formatarBrl(realAbsAtivo, 2)} · Flut ${formatarBrl(flutAbsAtivo, 2)}`, corPnl(liqAtivo));
                setBox(4, "Total B3 (Todos Ativos)", formatarBrl(liqGeral, 2), `Real ${formatarBrl(realGeral, 2)} · Flut ${formatarBrl(flutGeral, 2)} (${nPernasGeral})`, corPnl(liqGeral));
                return;
            }

            // Forex & Ouro (:8000): 2 cartoes do ativo selecionado + 2 cartoes do dia/conta MT5
            const saldo = mt5Dados ? Number(mt5Dados.saldo) : NaN;
            const equity = mt5Dados ? Number(mt5Dados.equity) : NaN;
            const flutAtivo = posAtivoMt5.reduce((s, p) => s + (Number(p.lucro_usd) || 0) + (Number(p.swap_usd) || 0), 0);
            const flutGeral = posMt5.reduce((s, p) => s + (Number(p.lucro_usd) || 0) + (Number(p.swap_usd) || 0), 0);

            if (diaMt5) {
                const realAtivo = diaAtivoMt5 ? (Number(diaAtivoMt5.realizado) || 0) : 0;
                const wAtivo = diaAtivoMt5 ? (Number(diaAtivoMt5.wins) || 0) : 0;
                const lAtivo = diaAtivoMt5 ? (Number(diaAtivoMt5.losses) || 0) : 0;
                const fAtivo = diaAtivoMt5 ? (Number(diaAtivoMt5.fechados) || 0) : 0;

                const realDia = Number(diaMt5.realizado) || 0;
                const commDia = Number(diaMt5.comissao) || 0;
                const liqDia = Number(diaMt5.liquido) || (realDia + flutGeral);
                const fDia = Number(diaMt5.fechados) || 0;
                const wDia = Number(diaMt5.wins) || 0;
                const lDia = Number(diaMt5.losses) || 0;

                setBox(1, `${sym} · Realizado (${dataCurta})`, formatarUsd(realAtivo, 2), `${wAtivo}W / ${lAtivo}L · ${fAtivo} fechados (líq. comm)`, corPnl(realAtivo));
                setBox(2, `${sym} · Flutuante (MT5)`, posAtivoMt5.length ? formatarUsd(flutAtivo, 2) : "US$ 0,00", `${posAtivoMt5.length} posição(ões) em ${sym}`, corPnl(flutAtivo));
                setBox(3, `Conta Dia (${dataCurta}) · Líquido`, formatarUsd(liqDia, 2), `Real ${formatarUsd(realDia, 2)} · Flut ${formatarUsd(flutGeral, 2)} · ${wDia}W/${lDia}L (${fDia})`, corPnl(liqDia));
                setBox(4, "MT5 Conta (DEMO)", isFinite(saldo) ? `US$ ${formatarNumero(saldo, 2)}` : "--", isFinite(equity) ? `Equity US$ ${formatarNumero(equity, 2)} · Comm ${formatarUsd(commDia, 2)}` : "aguardando MT5", "text-white");
                return;
            }

            const gSym = gainsPorAtivo[sym] || null;
            const realAtivo = gSym && typeof gSym.pnlUsd === "number" ? gSym.pnlUsd : null;

            setBox(1, `${sym} · Flutuante (MT5)`, posAtivoMt5.length ? formatarUsd(flutAtivo, 2) : "US$ 0,00", `${posAtivoMt5.length} posição(ões) em ${sym}`, corPnl(flutAtivo));
            setBox(2, `${sym} · Realizado`, realAtivo !== null ? formatarUsd(realAtivo, 2) : "--", gSym ? `${gSym.acertos}W / ${gSym.erros}L · ${gSym.entradas} ent.` : `sem fechadas em ${sym}`, realAtivo !== null ? corPnl(realAtivo) : "text-white");
            setBox(3, "MT5 Total · Flutuante", formatarUsd(flutGeral, 2), `${posMt5.length} posição(ões) na conta`, corPnl(flutGeral));
            setBox(4, "MT5 Conta (DEMO)", isFinite(saldo) ? `US$ ${formatarNumero(saldo, 2)}` : "--", isFinite(equity) ? `Equity US$ ${formatarNumero(equity, 2)}` : "aguardando MT5", "text-white");
        }
        function atualizarPnlCard(ativo) {
            const card = document.getElementById(`card-${ativo}`);
            if (!card) return;
            const el = card.querySelector('[data-campo="pnl-card"]');
            if (!el) return;
            const r = calcularPnlAtivo(ativo);
            el.innerText = `PnL: ${r.curto}`;
            el.className = `mt-1 text-[11px] font-mono font-bold ${r.classe}`;
        }
        function atualizarPnlPorOrigem() {
            const cx = document.getElementById("pnl-por-origem");
            if (!cx) return;
            const diaMt5 = (mt5Dados && mt5Dados.dia && typeof mt5Dados.dia === "object") ? mt5Dados.dia : null;
            const po = (diaMt5 && diaMt5.por_origem) ? diaMt5.por_origem : {};
            const moedaMt5 = String((mt5Dados && mt5Dados.moeda) || moedaPerfil()).toUpperCase();
            const itens = [
                { chave: "MACD", nome: "MACD", cor: "border-amber-500/40 text-amber-300" },
                { chave: "TELEMETRIA", nome: "Telemetria", cor: "border-emerald-500/40 text-emerald-300" },
                { chave: "GIRO", nome: "Giro Hedge", cor: "border-sky-500/40 text-sky-300" },
                { chave: "MANUAL", nome: "Manual (MT5)", cor: "border-fuchsia-500/40 text-fuchsia-300" },
            ];
            cx.innerHTML = itens.map((o) => {
                const r = po[o.chave] || { fechados: 0, wins: 0, losses: 0, realizado: 0 };
                const wl = (Number(r.wins) || 0) + (Number(r.losses) || 0);
                const wr = wl > 0 ? `${((Number(r.wins) / wl) * 100).toFixed(1).replace(".", ",")}%` : "--";
                const val = Number(r.realizado) || 0;
                const vCls = val > 0 ? "text-[#00c805]" : val < 0 ? "text-[#ff3b30]" : "text-slate-300";
                return `<div class="yf-card px-2.5 py-1.5">
                    <div class="text-[10px] uppercase tracking-wider text-[#9aa0a6] leading-tight">${o.nome}</div>
                    <div class="text-sm font-mono font-bold ${vCls} leading-tight">${formatarMoeda(val, 2, moedaMt5)}</div>
                    <div class="text-[10px] font-mono text-[#9aa0a6] leading-tight">${r.fechados || 0} fech. · ${r.wins || 0}W/${r.losses || 0}L · ${wr}</div>
                </div>`;
            }).join("");
        }

        function atualizarPnlTopo() {
            const alvo = document.getElementById("pnl-topo");
            if (alvo) {
                const r = calcularPnlAtivo(ativoSelecionado);
                alvo.innerText = r.texto;
                alvo.className = `mt-1 text-sm font-mono font-bold ${r.classe}`;
            }
            atualizarPlacarAcumulado();
            atualizarResumoTelaCheia();
            ORDEM_ATIVOS.forEach((a) => atualizarPnlCard(a));
            atualizarPnlPorOrigem();
        }

        async function carregarEficiencia() {
            const status = document.getElementById("efi-status");
            try {
                const resposta = await fetch(`${API_URL}/api/operacoes?limit=500`);
                if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
                const dados = await resposta.json();
                ultimasOperacoes = dados;
                renderizarFiltrosOps();
                renderizarEficiencia(dados);
            } catch (erro) {
                if (status) { status.innerText = "ERRO"; status.className = "text-xs font-bold px-2 py-1 rounded bg-[#ff3b30]/20 text-[#ff3b30]"; }
                adicionarLog("API", `falha ao ler /api/operacoes: ${erro.message}`);
            }
        }
        function alternarFiltroEfi(ativo) {
            if (!ativo) filtrosEfiSelecionados.clear();
            else if (filtrosEfiSelecionados.has(ativo)) filtrosEfiSelecionados.delete(ativo);
            else filtrosEfiSelecionados.add(ativo);
            if (ultimasOperacoes) renderizarEficiencia(ultimasOperacoes);
        }
        function renderizarEficiencia(dados) {
            const tbody = document.getElementById("efi-tabela");
            const el = (id) => document.getElementById(id);
            const mt5Ref = (dados && dados.mt5_posicoes) ? dados.mt5_posicoes : mt5Dados;
            if (mt5Ref) mt5Dados = mt5Ref;
            const diaMt5 = (mt5Ref && mt5Ref.dia && typeof mt5Ref.dia === "object") ? mt5Ref.dia : null;

            if (diaMt5) {
                const moedaMt5 = String(mt5Ref.moeda || moedaPerfil()).toUpperCase();
                const posAbertas = Array.isArray(mt5Ref.posicoes) ? mt5Ref.posicoes : [];
                const porAtivo = {};
                Object.keys(diaMt5.por_ativo || {}).forEach((a) => {
                    const r = diaMt5.por_ativo[a] || {};
                    porAtivo[a] = {
                        fechados: Number(r.fechados) || 0,
                        acertos: Number(r.wins) || 0,
                        erros: Number(r.losses) || 0,
                        abertas: 0,
                        realizado: Number(r.realizado) || 0,
                        flutuante: 0,
                        tele: Number(r.telemetria) || 0,
                        giro: Number(r.giro) || 0,
                        manual: Number(r.manual) || 0,
                    };
                });
                posAbertas.forEach((p) => {
                    const a = String(p.ativo || p.simbolo || "").toUpperCase();
                    if (!a) return;
                    if (!porAtivo[a]) {
                        porAtivo[a] = { fechados: 0, acertos: 0, erros: 0, abertas: 0, realizado: 0, flutuante: 0, tele: 0, giro: 0, manual: 0 };
                    }
                    porAtivo[a].abertas++;
                    porAtivo[a].flutuante += (Number(p.lucro_usd) || 0) + (Number(p.swap_usd) || 0);
                });

                const todosAtivos = Object.keys(porAtivo).sort();
                const cxFiltros = el("efi-filtros");
                if (cxFiltros) {
                    const chips = [`<button type="button" onclick="alternarFiltroEfi(null)" class="px-2.5 py-1 rounded-lg text-xs font-semibold cursor-pointer ${filtrosEfiSelecionados.size === 0 ? "bg-[#00c805] text-black" : "bg-[#2a2a2a] text-[#9aa0a6] hover:bg-[#3a3a3a]"}">Todos (${todosAtivos.length})</button>`];
                    todosAtivos.forEach((a) => {
                        const sel = filtrosEfiSelecionados.has(a);
                        chips.push(`<button type="button" onclick="alternarFiltroEfi('${a}')" class="px-2.5 py-1 rounded-lg text-xs font-semibold cursor-pointer ${sel ? "bg-white text-black" : "bg-[#2a2a2a] text-[#9aa0a6] hover:bg-[#3a3a3a]"}">${a}</button>`);
                    });
                    cxFiltros.innerHTML = chips.join("");
                }

                // Quebra por origem (Telemetria + Giro + Manual)
                const cxOrig = el("efi-por-origem");
                if (cxOrig) {
                    const po = diaMt5.por_origem || {};
                    const itensOrig = [
                        { chave: "MACD", nome: "MACD (ordem mae)", cor: "border-amber-500/40 text-amber-300" },
                        { chave: "TELEMETRIA", nome: "Telemetria", cor: "border-emerald-500/40 text-emerald-300" },
                        { chave: "GIRO", nome: "Giro Hedge", cor: "border-sky-500/40 text-sky-300" },
                        { chave: "MANUAL", nome: "Manual (MT5)", cor: "border-fuchsia-500/40 text-fuchsia-300" },
                    ];
                    cxOrig.innerHTML = itensOrig.map((o) => {
                        const r = po[o.chave] || { fechados: 0, wins: 0, losses: 0, realizado: 0 };
                        const wl = (r.wins || 0) + (r.losses || 0);
                        const wr = wl > 0 ? `${((r.wins / wl) * 100).toFixed(1).replace(".", ",")}%` : "--";
                        const val = Number(r.realizado) || 0;
                        const vCls = val > 0 ? "text-[#00c805]" : val < 0 ? "text-[#ff3b30]" : "text-slate-300";
                        return `<div class="bg-[#121212]/70 border ${o.cor} rounded-lg flex items-center justify-between">
                            <div>
                                <div class="text-[10px] uppercase font-bold">${o.nome}</div>
                                <div class="text-[11px] text-[#9aa0a6]">${r.fechados || 0} fech. (${r.wins || 0}W/${r.losses || 0}L · ${wr})</div>
                            </div>
                            <div class="text-sm font-bold ${vCls}">${formatarMoeda(val, 2, moedaMt5)}</div>
                        </div>`;
                    }).join("");
                }

                const ativos = filtrosEfiSelecionados.size
                    ? todosAtivos.filter((a) => filtrosEfiSelecionados.has(a))
                    : todosAtivos;

                if (tbody) {
                    if (!ativos.length) {
                        tbody.innerHTML = "<tr><td colspan='10' class='py-4 text-center text-[#9aa0a6]'>Sem negócios ou posições abertas no MT5 hoje.</td></tr>";
                    } else {
                        tbody.innerHTML = ativos.map((a) => {
                            const g = porAtivo[a];
                            const liq = g.realizado + g.flutuante;
                            const taxa = (g.acertos + g.erros) > 0 ? (g.acertos / (g.acertos + g.erros) * 100) : 0;
                            const corV = (v) => v > 0 ? "text-[#00c805]" : v < 0 ? "text-[#ff3b30]" : "text-slate-300";
                            return `<tr class="border-b border-[#2a2a2a]/60">
                                <td class="py-2 pr-3 font-bold text-white">${a}</td>
                                <td class="py-2 pr-3 text-right">${g.fechados}</td>
                                <td class="py-2 pr-3 text-right text-[#00c805]">${g.acertos}</td>
                                <td class="py-2 pr-3 text-right text-[#ff3b30]">${g.erros}</td>
                                <td class="py-2 pr-3 text-right text-amber-300">${g.abertas}</td>
                                <td class="py-2 pr-3 text-right">${taxa.toFixed(1).replace(".", ",")}%</td>
                                <td class="py-2 pr-3 text-right ${corV(g.realizado)}">${formatarMoeda(g.realizado, 2, moedaMt5)}</td>
                                <td class="py-2 pr-3 text-right ${corV(g.flutuante)}">${formatarMoeda(g.flutuante, 2, moedaMt5)}</td>
                                <td class="py-2 pr-3 text-right font-bold ${corV(liq)}">${formatarMoeda(liq, 2, moedaMt5)}</td>
                                <td class="py-2 text-right text-[#9aa0a6]">${g.tele}T / ${g.giro}G / <span class="${g.manual > 0 ? "text-fuchsia-300 font-bold" : ""}">${g.manual}M</span></td>
                            </tr>`;
                        }).join("");
                    }
                }

                // Totais conciliados 100% com o Placar (quando sem filtro usa os totais oficiais de diaMt5)
                const semFiltro = filtrosEfiSelecionados.size === 0;
                const totFech = semFiltro ? (Number(diaMt5.fechados) || 0) : ativos.reduce((s, a) => s + porAtivo[a].fechados, 0);
                const totAb = semFiltro ? posAbertas.length : ativos.reduce((s, a) => s + porAtivo[a].abertas, 0);
                const totW = semFiltro ? (Number(diaMt5.wins) || 0) : ativos.reduce((s, a) => s + porAtivo[a].acertos, 0);
                const totL = semFiltro ? (Number(diaMt5.losses) || 0) : ativos.reduce((s, a) => s + porAtivo[a].erros, 0);
                const totReal = semFiltro ? (Number(diaMt5.realizado) || 0) : ativos.reduce((s, a) => s + porAtivo[a].realizado, 0);
                const totFlut = semFiltro ? (Number(diaMt5.flutuante) || 0) : ativos.reduce((s, a) => s + porAtivo[a].flutuante, 0);
                const totLiq = semFiltro ? (Number(diaMt5.liquido) || (totReal + totFlut)) : (totReal + totFlut);
                const taxaTot = (totW + totL) > 0 ? (totW / (totW + totL) * 100) : 0;

                if (el("efi-entradas")) el("efi-entradas").innerText = formatarNumero(totFech);
                if (el("efi-encerradas")) el("efi-encerradas").innerText = formatarNumero(totAb);
                if (el("efi-acertos")) el("efi-acertos").innerText = `${totW} / ${totL}`;
                if (el("efi-taxa")) el("efi-taxa").innerText = `${taxaTot.toFixed(1).replace(".", ",")}%`;
                if (el("efi-pnl")) {
                    el("efi-pnl").innerText = formatarMoeda(totReal, 2, moedaMt5);
                    el("efi-pnl").className = `text-2xl font-mono font-bold ${totReal > 0 ? "text-[#00c805]" : totReal < 0 ? "text-[#ff3b30]" : "text-white"}`;
                }
                if (el("efi-melhor")) {
                    el("efi-melhor").innerText = formatarMoeda(totLiq, 2, moedaMt5);
                    el("efi-melhor").className = `text-2xl font-mono font-bold ${totLiq > 0 ? "text-[#00c805]" : totLiq < 0 ? "text-[#ff3b30]" : "text-white"}`;
                }
                // Curva de capital (hoje intraday ou historico multi-dia)
                const filtroSet = filtrosEfiSelecionados.size ? filtrosEfiSelecionados : null;
                if (curvaPeriodoSelecionado !== "hoje") {
                    renderizarCurvaHistorica(moedaMt5);
                } else {
                    const negocios = Array.isArray(diaMt5.negocios) ? diaMt5.negocios.slice() : [];
                    const ordenados = negocios
                        .filter((n) => !filtroSet || filtroSet.has(String(n.ativo || "").toUpperCase()))
                        .sort((a, b) => (Number(a.ts) || 0) - (Number(b.ts) || 0));
                    // Ajusta o inicio para bater com o total (o backend guarda apenas os ultimos 200 negocios)
                    const sumShown = ordenados.reduce((s, n) => s + (Number(n.liquido) || 0), 0);
                    const offsetInicial = filtroSet ? 0 : ((Number(diaMt5.realizado) || 0) - sumShown);
                    let cum = offsetInicial;
                    const pontosEquity = [];
                    const metaPontos = [];
                    ordenados.forEach((n) => {
                        const liqN = Number(n.liquido) || 0;
                        cum += liqN;
                        pontosEquity.push(cum);
                        const tsN = Number(n.ts) || 0;
                        const dtN = tsN > 0 ? new Date(tsN * 1000) : null;
                        const horaTxt = dtN && !isNaN(dtN.getTime())
                            ? dtN.toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" })
                            : "";
                        metaPontos.push({
                            labelX: horaTxt,
                            titulo: `${horaTxt || "Trade"} · ${String(n.ativo || "").toUpperCase()}`,
                            delta: liqN,
                        });
                    });
                    const infoEq = document.getElementById("efi-equity-info");
                    if (infoEq) {
                        const final = pontosEquity.length ? pontosEquity[pontosEquity.length - 1] : 0;
                        infoEq.innerText = `${pontosEquity.length} negócio(s) • final ${formatarMoeda(final, 2, moedaMt5)}`;
                        infoEq.className = `text-[11px] font-mono ${final >= 0 ? "text-[#00c805]" : "text-[#ff3b30]"}`;
                    }
                    desenharCurvaCapital("efi-equity-canvas", pontosEquity, moedaMt5, { meta: metaPontos });
                }

                const status = el("efi-status");
                if (status) {
                    status.innerText = `${ativos.length} ativo(s) • ${diaMt5.data_brt || "Hoje"}`;
                    status.className = "text-xs font-bold px-2 py-1 rounded bg-[#00c805]/20 text-[#00c805]";
                }
                return;
            }

            // Fallback apenas quando MT5 ainda nao conectou
            const decisoes = (dados.decisoes || []);
            const porAtivo = {};
            decisoes.forEach((d) => {
                const a = (d.ativo || "DESCONHECIDO").toUpperCase();
                if (!porAtivo[a]) porAtivo[a] = { entradas: 0, acertos: 0, erros: 0, expirados: 0, pnl: 0, pnlUsd: 0 };
                const g = porAtivo[a];
                g.entradas++;
                if (d.resultado === "ACERTO") g.acertos++;
                else if (d.resultado === "ERRO") g.erros++;
                else if (d.resultado === "EXPIRADO") g.expirados++;
                const usd = pnlUsdDaDecisao(d);
                if (usd !== null) g.pnlUsd += usd;
            });
            const ativos = Object.keys(porAtivo).sort();
            if (tbody) {
                tbody.innerHTML = ativos.length ? ativos.map((a) => {
                    const g = porAtivo[a];
                    const taxa = (g.acertos + g.erros) > 0 ? (g.acertos / (g.acertos + g.erros) * 100) : 0;
                    return `<tr class="border-b border-[#2a2a2a]/60">
                        <td class="py-2 pr-3">${a}</td><td class="py-2 pr-3 text-right">${g.entradas}</td>
                        <td class="py-2 pr-3 text-right text-[#00c805]">${g.acertos}</td><td class="py-2 pr-3 text-right text-[#ff3b30]">${g.erros}</td>
                        <td class="py-2 pr-3 text-right">0</td><td class="py-2 pr-3 text-right">${taxa.toFixed(1).replace(".", ",")}%</td>
                        <td class="py-2 pr-3 text-right">${formatarMoeda(g.pnlUsd, 2, moedaDoAtivo(a))}</td><td class="py-2 pr-3 text-right">--</td>
                        <td class="py-2 pr-3 text-right">${formatarMoeda(g.pnlUsd, 2, moedaDoAtivo(a))}</td><td class="py-2 text-right">SIM</td>
                    </tr>`;
                }).join("") : "<tr><td colspan='10' class='py-4 text-center text-[#9aa0a6]'>Sem dados.</td></tr>";
            }
            // Curva de capital (fallback por decisoes)
            const decisoesEq = (dados.decisoes || []).slice().sort((a, b) => (Number(a.ts) || 0) - (Number(b.ts) || 0));
            let cumEq = 0;
            const ptsEq = decisoesEq.map((d) => { const p = pnlUsdDaDecisao(d); if (p !== null) cumEq += p; return cumEq; });
            const infoEq2 = document.getElementById("efi-equity-info");
            if (infoEq2 && ptsEq.length) {
                const final = ptsEq[ptsEq.length - 1];
                infoEq2.innerText = `${ptsEq.length} decisão(ões) • final ${formatarMoeda(final, 2, moedaDoAtivo(decisoesEq[decisoesEq.length-1]?.ativo))}`;
                infoEq2.className = `text-[11px] font-mono ${final >= 0 ? "text-[#00c805]" : "text-[#ff3b30]"}`;
            }
            desenharCurvaCapital("efi-equity-canvas", ptsEq, moedaPerfil());
        }

        let curvaPeriodoSelecionado = "hoje";
        let curvaEscalaSimetrica = false;
        let curvaHistoricoReqId = 0;
        let curvaUltimoDesenho = null;
        let curvaHoverIdx = null;
        let curvaEventosVinculados = false;

        function selecionarPeriodoCurva(periodo) {
            curvaPeriodoSelecionado = String(periodo || "hoje");
            curvaHoverIdx = null;
            ["hoje", "7", "30", "0"].forEach((p) => {
                const btn = document.getElementById(`btn-curva-${p}`);
                if (!btn) return;
                const ativo = p === curvaPeriodoSelecionado;
                btn.className = ativo
                    ? "px-2 py-0.5 rounded bg-[#00c805]/20 text-[#00c805] font-bold cursor-pointer"
                    : "px-2 py-0.5 rounded text-[#9aa0a6] hover:text-white cursor-pointer";
            });
            if (curvaPeriodoSelecionado === "hoje") {
                if (typeof renderizarEficiencia === "function" && ultimasOperacoes) {
                    renderizarEficiencia(ultimasOperacoes);
                }
            } else {
                renderizarCurvaHistorica(moedaPerfil());
            }
        }

        function alternarEscalaCurva() {
            curvaEscalaSimetrica = !curvaEscalaSimetrica;
            const btn = document.getElementById("btn-curva-escala");
            if (btn) {
                btn.innerText = curvaEscalaSimetrica ? "Escala: Zero Central" : "Escala: Auto";
                btn.className = curvaEscalaSimetrica
                    ? "px-2 py-0.5 rounded bg-[#38bdf8]/20 border border-[#38bdf8]/50 text-[11px] font-mono text-[#38bdf8] cursor-pointer"
                    : "px-2 py-0.5 rounded bg-[#1a1a1a] border border-[#2a2a2a] text-[11px] font-mono text-[#9aa0a6] hover:text-white cursor-pointer";
            }
            if (curvaUltimoDesenho) {
                desenharCurvaCapital(
                    curvaUltimoDesenho.canvasId,
                    curvaUltimoDesenho.pontos,
                    curvaUltimoDesenho.moeda,
                    curvaUltimoDesenho.opcoes
                );
            }
        }

        async function renderizarCurvaHistorica(moedaFallback) {
            const reqId = ++curvaHistoricoReqId;
            const dias = Number(curvaPeriodoSelecionado) || 0;
            const filtroAtivos = Array.from(filtrosEfiSelecionados).join(",");
            const url = `${API_URL}/api/mt5/historico_curva?dias=${encodeURIComponent(dias)}&ativo=${encodeURIComponent(filtroAtivos)}`;
            try {
                const resp = await fetch(url);
                if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                const dados = await resp.json();
                if (reqId !== curvaHistoricoReqId) return;
                const serie = Array.isArray(dados.dias) ? dados.dias : [];
                const moeda = dados.moeda || moedaFallback || moedaPerfil();
                const pontos = serie.map((d) => Number(d.acum_realizado) || 0);
                const meta = serie.map((d) => {
                    const partes = String(d.data || "").split("-");
                    const lbl = partes.length === 3 ? `${partes[2]}/${partes[1]}` : String(d.data || "");
                    return {
                        labelX: lbl,
                        titulo: `${lbl} (${d.fechados || 0} tr · ${d.wins || 0}W/${d.losses || 0}L)`,
                        delta: Number(d.realizado) || 0,
                    };
                });
                const infoEq = document.getElementById("efi-equity-info");
                if (infoEq) {
                    const final = pontos.length ? pontos[pontos.length - 1] : 0;
                    const totTr = serie.reduce((s, d) => s + (Number(d.fechados) || 0), 0);
                    infoEq.innerText = `${serie.length} dia(s) · ${totTr} tr • acum. ${formatarMoeda(final, 2, moeda)}`;
                    infoEq.className = `text-[11px] font-mono ${final >= 0 ? "text-[#00c805]" : "text-[#ff3b30]"}`;
                }
                desenharCurvaCapital("efi-equity-canvas", pontos, moeda, { meta });
            } catch (err) {
                const infoEq = document.getElementById("efi-equity-info");
                if (infoEq) infoEq.innerText = `Falha ao carregar histórico: ${err.message}`;
            }
        }

        function _passoEscalaLimpo(range, divisoesAlvo) {
            if (!isFinite(range) || range <= 0) return 1;
            const bruto = range / Math.max(2, divisoesAlvo || 5);
            const pot = Math.pow(10, Math.floor(Math.log10(bruto)));
            const norm = bruto / pot;
            let mult = 1;
            if (norm <= 1) mult = 1;
            else if (norm <= 2) mult = 2;
            else if (norm <= 2.5) mult = 2.5;
            else if (norm <= 5) mult = 5;
            else mult = 10;
            return mult * pot;
        }

        function _formatarTickMoeda(valor, moeda) {
            const simb = moeda === "BRL" ? "R$" : "$";
            const abs = Math.abs(valor);
            const sinal = valor < 0 ? "-" : "";
            if (abs >= 10000) return `${sinal}${simb}${(abs / 1000).toFixed(1)}k`;
            if (abs >= 100) return `${sinal}${simb}${abs.toFixed(0)}`;
            if (abs === 0) return `${simb}0`;
            return `${sinal}${simb}${abs.toFixed(1)}`;
        }

        function desenharCurvaCapital(canvasId, pontos, moeda, opcoes = {}) {
            const canvas = document.getElementById(canvasId);
            if (!canvas) return;
            curvaUltimoDesenho = { canvasId, pontos, moeda, opcoes };
            if (!curvaEventosVinculados && canvasId === "efi-equity-canvas") {
                curvaEventosVinculados = true;
                canvas.addEventListener("mousemove", (ev) => {
                    if (!curvaUltimoDesenho || !curvaUltimoDesenho.pontos || !curvaUltimoDesenho.pontos.length) return;
                    const r = canvas.getBoundingClientRect();
                    const padL = 68, padR = 16;
                    const pw = Math.max(10, r.width - padL - padR);
                    const nPts = curvaUltimoDesenho.pontos.length;
                    const rel = Math.max(0, Math.min(1, (ev.clientX - r.left - padL) / pw));
                    const idx = nPts > 1 ? Math.round(rel * (nPts - 1)) : 0;
                    if (idx !== curvaHoverIdx) {
                        curvaHoverIdx = idx;
                        desenharCurvaCapital(
                            curvaUltimoDesenho.canvasId,
                            curvaUltimoDesenho.pontos,
                            curvaUltimoDesenho.moeda,
                            curvaUltimoDesenho.opcoes
                        );
                    }
                });
                canvas.addEventListener("mouseleave", () => {
                    if (curvaHoverIdx !== null) {
                        curvaHoverIdx = null;
                        if (curvaUltimoDesenho) {
                            desenharCurvaCapital(
                                curvaUltimoDesenho.canvasId,
                                curvaUltimoDesenho.pontos,
                                curvaUltimoDesenho.moeda,
                                curvaUltimoDesenho.opcoes
                            );
                        }
                    }
                });
            }

            const ctx = canvas.getContext("2d");
            const dpr = window.devicePixelRatio || 1;
            const rect = canvas.getBoundingClientRect();
            const w = Math.max(10, rect.width || canvas.clientWidth || 600);
            const h = Math.max(10, rect.height || canvas.clientHeight || 260);
            canvas.width = w * dpr;
            canvas.height = h * dpr;
            canvas.style.width = w + "px";
            canvas.style.height = h + "px";
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            ctx.clearRect(0, 0, w, h);
            ctx.fillStyle = "#121212";
            ctx.fillRect(0, 0, w, h);
            const pad = { l: 68, r: 16, t: 18, b: 30 };
            const pw = w - pad.l - pad.r;
            const ph = h - pad.t - pad.b;
            if (!pontos || !pontos.length) {
                ctx.fillStyle = "#9aa0a6";
                ctx.font = "12px sans-serif";
                ctx.textAlign = "center";
                ctx.fillText("Sem dados para a curva", w / 2, h / 2);
                return;
            }

            const vals = pontos.concat([0]);
            let min = Math.min.apply(null, vals);
            let max = Math.max.apply(null, vals);
            if (curvaEscalaSimetrica) {
                const absMax = Math.max(Math.abs(min), Math.abs(max), 1);
                min = -absMax;
                max = absMax;
            } else if (min === max) {
                min -= 1;
                max += 1;
            }
            const passoY = _passoEscalaLimpo(max - min, 6);
            min = Math.floor(min / passoY) * passoY;
            max = Math.ceil(max / passoY) * passoY;
            if (min === max) { min -= passoY; max += passoY; }
            const range = max - min;
            const n = pontos.length;
            const x = (i) => pad.l + (n > 1 ? (i / (n - 1)) * pw : pw / 2);
            const y = (v) => pad.t + (1 - (v - min) / range) * ph;
            const y0 = y(0);

            // Grade horizontal e escala Y
            ctx.font = "10px monospace";
            ctx.textAlign = "right";
            for (let tick = min; tick <= max + passoY * 0.001; tick += passoY) {
                const tv = Math.abs(tick) < passoY * 1e-6 ? 0 : tick;
                const yy = y(tv);
                const ehZero = tv === 0;
                ctx.strokeStyle = ehZero ? "rgba(255,255,255,0.28)" : "rgba(255,255,255,0.07)";
                ctx.lineWidth = ehZero ? 1.1 : 1;
                ctx.beginPath();
                ctx.moveTo(pad.l, yy);
                ctx.lineTo(w - pad.r, yy);
                ctx.stroke();
                ctx.fillStyle = ehZero ? "#e5e7eb" : "#9aa0a6";
                ctx.fillText(_formatarTickMoeda(tv, moeda), pad.l - 6, yy + 3);
            }

            // Grade vertical e escala X (horarios ou datas)
            const meta = Array.isArray(opcoes.meta) ? opcoes.meta : [];
            const maxTicksX = Math.max(2, Math.min(8, Math.floor(pw / 75)));
            ctx.textAlign = "center";
            ctx.fillStyle = "#9aa0a6";
            for (let k = 0; k < maxTicksX; k++) {
                const idxX = n > 1 ? Math.round((k / (maxTicksX - 1)) * (n - 1)) : 0;
                const xx = x(idxX);
                ctx.strokeStyle = "rgba(255,255,255,0.05)";
                ctx.lineWidth = 1;
                ctx.beginPath();
                ctx.moveTo(xx, pad.t);
                ctx.lineTo(xx, h - pad.b);
                ctx.stroke();
                const lblX = (meta[idxX] && meta[idxX].labelX) ? meta[idxX].labelX : `#${idxX + 1}`;
                ctx.fillText(lblX, xx, h - 10);
            }

            const last = pontos[pontos.length - 1];
            ctx.strokeStyle = last >= 0 ? "#00c805" : "#ff3b30";
            ctx.lineWidth = 1.8;
            ctx.beginPath();
            pontos.forEach((v, i) => { if (i === 0) ctx.moveTo(x(i), y(v)); else ctx.lineTo(x(i), y(v)); });
            ctx.stroke();
            ctx.lineTo(x(n - 1), y0);
            ctx.lineTo(x(0), y0);
            ctx.closePath();
            const grad = ctx.createLinearGradient(0, pad.t, 0, h - pad.b);
            if (last >= 0) { grad.addColorStop(0, "rgba(0,200,5,0.28)"); grad.addColorStop(1, "rgba(0,200,5,0)"); }
            else { grad.addColorStop(0, "rgba(255,59,48,0)"); grad.addColorStop(1, "rgba(255,59,48,0.28)"); }
            ctx.fillStyle = grad;
            ctx.fill();
            ctx.fillStyle = last >= 0 ? "#00c805" : "#ff3b30";
            ctx.beginPath(); ctx.arc(x(n - 1), y(last), 3.5, 0, Math.PI * 2); ctx.fill();

            // Crosshair e tooltip interativo no hover
            if (curvaHoverIdx !== null && curvaHoverIdx >= 0 && curvaHoverIdx < n) {
                const hi = curvaHoverIdx;
                const hx = x(hi);
                const hv = pontos[hi];
                const hy = y(hv);
                ctx.strokeStyle = "rgba(56,189,248,0.45)";
                ctx.lineWidth = 1;
                ctx.setLineDash([4, 3]);
                ctx.beginPath(); ctx.moveTo(hx, pad.t); ctx.lineTo(hx, h - pad.b); ctx.stroke();
                ctx.beginPath(); ctx.moveTo(pad.l, hy); ctx.lineTo(w - pad.r, hy); ctx.stroke();
                ctx.setLineDash([]);
                ctx.fillStyle = "#38bdf8";
                ctx.beginPath(); ctx.arc(hx, hy, 4.5, 0, Math.PI * 2); ctx.fill();

                const m = meta[hi] || {};
                const l1 = m.titulo || `#${hi + 1}`;
                const l2 = `Acum: ${formatarMoeda(hv, 2, moeda)}`;
                const l3 = typeof m.delta === "number" ? `Var: ${formatarMoeda(m.delta, 2, moeda)}` : "";
                ctx.font = "11px monospace";
                const boxW = Math.max(ctx.measureText(l1).width, ctx.measureText(l2).width, ctx.measureText(l3).width) + 18;
                const boxH = l3 ? 52 : 38;
                let bx = hx + 10;
                if (bx + boxW > w - pad.r) bx = hx - boxW - 10;
                const by = Math.max(pad.t, Math.min(h - pad.b - boxH, hy - boxH / 2));
                ctx.fillStyle = "rgba(20, 20, 22, 0.94)";
                ctx.strokeStyle = "rgba(56,189,248,0.6)";
                ctx.lineWidth = 1;
                ctx.fillRect(bx, by, boxW, boxH);
                ctx.strokeRect(bx, by, boxW, boxH);
                ctx.textAlign = "left";
                ctx.fillStyle = "#9aa0a6";
                ctx.fillText(l1, bx + 9, by + 14);
                ctx.fillStyle = hv >= 0 ? "#00c805" : "#ff3b30";
                ctx.fillText(l2, bx + 9, by + 29);
                if (l3) {
                    ctx.fillStyle = m.delta >= 0 ? "#38bdf8" : "#f59e0b";
                    ctx.fillText(l3, bx + 9, by + 44);
                }
            }
        }

        async function carregarStatusInicial() {
            try {
                const resposta = await fetch(`${API_URL}/api/status`);
                if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
                const dados = await resposta.json();
                if (dados.moeda) {
                    moedaBackend = String(dados.moeda).toUpperCase();
                    atualizarRotulosMoeda();
                }
                const config = dados.configuracao_risco;
                configAtual = config || {};
                // Ativos padrao do perfil (B3: EXECUTOR_ATIVOS do .env.b3) antes de qualquer config.
                (Array.isArray(dados.ativos_padrao) ? dados.ativos_padrao : []).forEach((a) => garantirAtivo(a));
                controleAtivos = dados.controle_ativos || {};
                aplicarEstadoBloqueio(Boolean(dados.bloqueado));
                if (dados.renko_blocos && typeof dados.renko_blocos === "object") {
                    Object.keys(dados.renko_blocos).forEach((k) => {
                        const v = Number(dados.renko_blocos[k]);
                        if (isFinite(v) && v > 0) renkoBlocosRobo[String(k).toUpperCase()] = v;
                    });
                }
                ORDEM_ATIVOS.forEach((ativo) => {
                    const card = document.getElementById(`card-${ativo}`);
                    if (card) {
                        const pausado = String(controleAtivos[ativo] || "PLAY").toUpperCase() === "PAUSE";
                        aplicarEstadoControleCard(card, ativo, pausado);
                    }
                    atualizarCampoRenkoCard(ativo);
                });
                atualizarControleRenkoGrafico();
                if (tipoGraficoSelecionado === "renko") {
                    delete estadoRenko[ativoSelecionado];
                    desenharGraficoPrincipal(true);
                }
                adicionarLog("API", `status=${dados.status} redis=${dados.redis}`);
                // Sem config salva, desenha o formulario com os padroes para
                // permitir escolher os ativos e salvar pela primeira vez.
                preencherFormulario(config || {});
                carregarAlertas();
            } catch (erro) {
                adicionarLog("API", `falha ao ler /api/status: ${erro.message}`);
            }
        }
        function preencherFormulario(config) {
            document.getElementById("cfg-capital").value = config.capital_total ?? 50000;
            document.getElementById("cfg-risco").value = config.risco_por_operacao_pct ?? 1;
            document.getElementById("cfg-stop").value = config.stop_loss_pct ?? 0.15;
            document.getElementById("cfg-gain").value = config.take_profit_pct ?? 0.30;
            document.getElementById("cfg-max-pos").value = config.max_posicoes_abertas ?? 3;
            const cfgConta = document.getElementById("cfg-conta-demo");
            if (cfgConta && config.conta_demo) cfgConta.value = config.conta_demo;
            const cfgStopFin = document.getElementById("cfg-stop-financeiro");
            if (cfgStopFin) cfgStopFin.value = config.stop_financeiro_usd ?? 0;
            document.getElementById("cfg-operar").checked = Boolean(config.operar ?? config.robo_ativo);
            const autorizados = (Array.isArray(config.ativos) && config.ativos.length ? config.ativos : [config.ativo].filter(Boolean))
                .map((a) => String(a).toUpperCase())
                .filter((a) => !ATIVOS_OCULTOS.has(a));
            // No perfil B3 a tela so mostra contratos WIN/WDO: nunca o seed Forex.
            let autorizadosEfetivos = autorizados;
            if (ehPerfilB3()) {
                const autorizadosB3 = autorizados.filter((a) => ehAtivoB3(a));
                if (autorizadosB3.length) ativosConhecidos = autorizadosB3.slice();
                ORDEM_ATIVOS = ativosConhecidos;
                if (!ativosConhecidos.includes(ativoSelecionado)) {
                    selecionarAtivo(ativosConhecidos[0] || "");
                }
                renderizarSidebar();
                sincronizarMultiAposAtivos();
                autorizadosEfetivos = autorizadosB3;
            } else {
                autorizados.forEach((a) => garantirAtivo(a));
            }
            autorizadosAtuais = autorizadosEfetivos;
            renderizarAtivosAutorizados(autorizadosEfetivos);
            renderizarParametrosAtivos(config.parametros_ativos || {}, config);
        }
        function renderizarParametrosAtivos(parametros, config) {
            const caixa = document.getElementById("cfg-parametros-ativos");
            if (!caixa) return;
            const lista = Array.from(new Set([
                ...((config && Array.isArray(config.ativos)) ? config.ativos : []),
                ...ativosConhecidos,
                ...autorizadosAtuais,
                ...Object.keys(parametros || {}),
            ])).map((a) => String(a).toUpperCase()).filter((a) => !ATIVOS_OCULTOS.has(a));
            caixa.innerHTML = "";
            lista.forEach((ativo) => {
                const p = (parametros || {})[ativo] || {};
                const brickAtual = brickSizeRoboDoAtivo(ativo);
                const pf = precisaoDoAtivo(ativo);
                const linha = document.createElement("div");
                linha.className = "grid grid-cols-[minmax(76px,1.2fr)_repeat(5,minmax(68px,1fr))] gap-2 items-center";
                linha.dataset.parametroAtivo = ativo;
                const nome = document.createElement("span");
                nome.className = "text-xs font-mono text-slate-300";
                nome.textContent = ativo;
                linha.appendChild(nome);
                const campos = [
                    { chave: "stop_loss_pct", valor: p.stop_loss_pct, placeholder: "global", passo: "0.001" },
                    { chave: "take_profit_pct", valor: p.take_profit_pct, placeholder: "global", passo: "0.001" },
                    { chave: "cooldown_s", valor: p.cooldown_s, placeholder: "120", passo: "1" },
                    { chave: "lote", valor: p.lote, placeholder: "1.0", passo: "0.01" },
                    { chave: "brick_size", valor: Number(brickAtual.toFixed(Math.max(pf.precision, 2))), placeholder: "bloco", passo: String(passoBlocoRenko(ativo, brickAtual)) },
                ];
                campos.forEach((campo) => {
                    const input = document.createElement("input");
                    input.type = "number";
                    input.min = campo.chave === "cooldown_s" ? "0" : "0.00001";
                    input.step = campo.passo;
                    input.dataset.campo = campo.chave;
                    input.className = "w-full bg-[#121212] border border-[#2a2a2a] rounded px-2 py-1 text-xs font-mono focus:outline-none focus:border-[#00c805]";
                    input.placeholder = campo.placeholder;
                    if (campo.valor !== undefined && campo.valor !== null) input.value = campo.valor;
                    if (campo.chave === "brick_size") {
                        input.onchange = () => definirBlocoRobo(ativo, input.value);
                    }
                    linha.appendChild(input);
                });
                caixa.appendChild(linha);
            });
        }
        function parametrosAtivosDoFormulario() {
                            const resultado = {};
            document.querySelectorAll("#cfg-parametros-ativos [data-parametro-ativo]").forEach((linha) => {
                const ativo = linha.dataset.parametroAtivo;
                const stop = linha.querySelector('[data-campo="stop_loss_pct"]').value.trim();
                const alvo = linha.querySelector('[data-campo="take_profit_pct"]').value.trim();
                const cooldown = linha.querySelector('[data-campo="cooldown_s"]').value.trim();
                const lote = linha.querySelector('[data-campo="lote"]').value.trim();
                if (!stop && !alvo && !cooldown && !lote) return;
                if (!stop || !alvo) throw new Error(`preencha stop e alvo de ${ativo} (ou deixe a linha vazia)`);
                const stopNum = Number(stop);
                const alvoNum = Number(alvo);
                const cooldownNum = cooldown === "" ? 120 : Number(cooldown);
                const loteNum = lote === "" ? 1.0 : Number(lote);
                if (!(stopNum > 0) || !(alvoNum > 0) || !(cooldownNum >= 0) || !(loteNum > 0)) throw new Error(`valores inválidos em ${ativo}`);
                resultado[ativo] = { stop_loss_pct: stopNum, take_profit_pct: alvoNum, cooldown_s: cooldownNum, lote: loteNum };
            });
            return resultado;
        }
        function renderizarAtivosAutorizados(autorizados) {
            const caixa = document.getElementById("cfg-ativos");
            if (!caixa) return;
            const lista = ativosConhecidos
                .concat(autorizados.filter((a) => !ativosConhecidos.includes(a)))
                .filter((a) => !ATIVOS_OCULTOS.has(a));
            caixa.innerHTML = "";
            lista.forEach((ativo) => {
                const rotulo = document.createElement("label");
                rotulo.className = "flex items-center gap-2 text-sm text-slate-300";
                const input = document.createElement("input");
                input.type = "checkbox";
                input.className = "w-4 h-4 accent-[#00c805] cursor-pointer";
                input.dataset.ativo = ativo;
                input.checked = autorizados.includes(ativo);
                rotulo.appendChild(input);
                rotulo.appendChild(document.createTextNode(ativo));
                caixa.appendChild(rotulo);
            });
        }
        function ativosSelecionados() {
            return Array.from(document.querySelectorAll("#cfg-ativos input[data-ativo]")).filter((el) => el.checked).map((el) => el.dataset.ativo);
        }
        async function salvarConfiguracao() {
            const botao = document.querySelector('button[onclick="salvarConfiguracao()"]');
            if (botao) { botao.classList.add("btn-loading"); botao.disabled = true; }
            const ativos = ativosSelecionados();
            if (!ativos.length) { adicionarLog("ERRO", "selecione ao menos um ativo autorizado."); if (botao) { botao.classList.remove("btn-loading"); botao.disabled = false; } return; }
            let parametrosAtivos;
            try { parametrosAtivos = parametrosAtivosDoFormulario(); } catch (erro) { adicionarLog("ERRO", erro.message); if (botao) { botao.classList.remove("btn-loading"); botao.disabled = false; } return; }
            const corpo = {
                capital_total: Number(document.getElementById("cfg-capital").value),
                risco_por_operacao_pct: Number(document.getElementById("cfg-risco").value),
                stop_loss_pct: Number(document.getElementById("cfg-stop").value),
                take_profit_pct: Number(document.getElementById("cfg-gain").value),
                max_posicoes_abertas: Number(document.getElementById("cfg-max-pos").value),
                stop_financeiro_usd: Number((document.getElementById("cfg-stop-financeiro") || {}).value || 0),
                conta_demo: Number(document.getElementById("cfg-conta-demo").value) || 25408677,
                operar: document.getElementById("cfg-operar").checked,
                ativos: ativos,
                ativo: ativos[0],
                parametros_ativos: parametrosAtivos,
            };
            try {
                const resposta = await fetch(`${API_URL}/api/configuracao`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corpo) });
                const dados = await resposta.json();
                if (!resposta.ok) { const detalhe = dados.detail; throw new Error(typeof detalhe === "string" ? detalhe : JSON.stringify(detalhe)); }
                configAtual = corpo;
                // Persiste tambem os blocos Renko definidos na tabela de parametros por ativo.
                const linhasBloco = Array.from(document.querySelectorAll("#cfg-parametros-ativos [data-parametro-ativo]"));
                for (const linha of linhasBloco) {
                    const sym = linha.dataset.parametroAtivo;
                    const inpBloco = linha.querySelector('[data-campo="brick_size"]');
                    if (!sym || !inpBloco) continue;
                    const val = Number(String(inpBloco.value).replace(",", "."));
                    if (isFinite(val) && val > 0 && renkoBlocosRobo[sym] !== val) {
                        await definirBlocoRobo(sym, val);
                    }
                }
                adicionarLog("API", `configuração salva: operar=${corpo.operar} ativos=${ativos.join(",")} stop_financeiro_usd=${corpo.stop_financeiro_usd}`);
                renderizarCamadas();
            } catch (erro) {
                adicionarLog("ERRO", `falha ao salvar configuração: ${erro.message}`);
                if (botao) { botao.classList.remove("btn-loading"); botao.classList.add("btn-erro"); botao.innerText = "Salvar..." ; setTimeout(() => { botao.classList.remove("btn-erro"); botao.classList.remove("btn-loading"); botao.disabled = false; botao.innerText = "Salvar Parâmetros no Redis"; }, 1800); }
            }
            if (botao) { botao.classList.remove("btn-loading"); botao.classList.add("btn-ok"); botao.innerText = "Salvo"; setTimeout(() => { botao.classList.remove("btn-ok"); botao.classList.remove("btn-loading"); botao.disabled = false; botao.innerText = "Salvar Parâmetros no Redis"; }, 1800); }
        }
        function aplicarEstadoBloqueio(bloqueado) {
            const botao = document.getElementById("btn-desbloquear");
            if (!botao) return;
            botao.disabled = !bloqueado;
            botao.innerText = bloqueado ? "BLOQUEADO: liberar novas entradas" : "Entradas liberadas";
        }
        async function acionarPanico() {
            if (!confirm("Zerar TODAS as posições deste perfil (ordem mãe, Giro e manuais), cancelar pendentes e bloquear novas entradas?")) return;
            const botao = document.getElementById("btn-panico");
            if (botao) { botao.disabled = true; botao.innerText = "Zerando..."; }
            try {
                const resposta = await fetch(`${API_URL}/api/controle/panico`, { method: "POST" });
                const dados = await resposta.json();
                if (!resposta.ok) throw new Error(dados.detail || `HTTP ${resposta.status}`);
                aplicarEstadoBloqueio(true);
                if (dados.confirmado) {
                    adicionarLog("PÂNICO", "tudo zerado e novas entradas bloqueadas.");
                } else {
                    const aviso = `Entradas bloqueadas, mas o fechamento NÃO foi confirmado (restantes: ${dados.restantes ?? "?"}). Confira o MT5 agora. ${(dados.erros || []).join("; ")}`;
                    adicionarLog("ERRO", aviso);
                    alert(aviso);
                }
            } catch (erro) {
                adicionarLog("ERRO", `falha no pânico: ${erro.message}`);
                alert(`O pânico falhou: ${erro.message}. Feche as posições direto no MT5.`);
            } finally {
                if (botao) { botao.disabled = false; botao.innerText = "PÂNICO: zerar tudo e bloquear"; }
            }
        }
        async function desbloquearEntradas() {
            if (!confirm("Liberar novas entradas automáticas e manuais?")) return;
            try {
                const resposta = await fetch(`${API_URL}/api/controle/desbloquear`, { method: "POST" });
                const dados = await resposta.json();
                if (!resposta.ok) throw new Error(dados.detail || `HTTP ${resposta.status}`);
                aplicarEstadoBloqueio(false);
                adicionarLog("PÂNICO", "novas entradas liberadas.");
            } catch (erro) {
                adicionarLog("ERRO", `falha ao liberar entradas: ${erro.message}`);
            }
        }

        // ---------- Seletor Forex / B3 + Titulo/URL/Favicon ----------
        function definirFavicon(corFundo, corTexto, sigla) {
            const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="${corFundo}"/><text x="50%" y="54%" dominant-baseline="middle" text-anchor="middle" font-family="Arial,sans-serif" font-weight="900" font-size="30" fill="${corTexto}">${sigla}</text></svg>`;
            let link = document.querySelector("link[rel='icon']");
            if (!link) {
                link = document.createElement("link");
                link.rel = "icon";
                document.head.appendChild(link);
            }
            link.href = "data:image/svg+xml," + encodeURIComponent(svg);
        }
        function atualizarSeletorMercado() {
            const ehB3 = ehPerfilB3();
            const btn = document.getElementById("btn-mercado");
            if (btn) {
                btn.innerText = ehB3 ? "B3" : "FOREX";
                btn.title = ehB3 ? "Clique para ir para Forex" : "Clique para ir para B3";
            }
            document.title = ehB3 ? "AI Trader · B3 (WIN/WDO · BRL)" : "AI Trader · Forex & Ouro (USD)";
            definirFavicon(ehB3 ? "#2563eb" : "#00c805", ehB3 ? "#ffffff" : "#000000", ehB3 ? "B3" : "FX");
            atualizarRotulosMoeda();
            const rotaEsperada = ehB3 ? "/b3" : "/forex";
            if (location.pathname === "/" || location.pathname === "/index.html") {
                try { history.replaceState(null, "", rotaEsperada); } catch (e) {}
            }
        }
        function alternarMercado() {
            trocarMercado(ehPerfilB3() ? "forex" : "b3");
        }
        function trocarMercado(destino) {
            const host = location.hostname || "127.0.0.1";
            const proto = location.protocol || "http:";
            const portaAlvo = destino === "b3" ? "8001" : "8000";
            const rotaAlvo = destino === "b3" ? "/b3" : "/forex";
            if (location.port === portaAlvo && location.pathname === rotaAlvo) return;
            window.location.href = `${proto}//${host}:${portaAlvo}${rotaAlvo}`;
        }

        // ---------- Boleta Chart Trading (padrao ProfitChart · ordens manuais magic=0) ----------
        let boletaAtiva = (() => {
            try {
                const s = localStorage.getItem("b3_boleta_profit_ativa");
                return s === null ? true : s === "1";
            } catch (e) { return true; }
        })();
        let boletaOcupada = false;
        let boletaTimerUi = 0;
        let boletaAtivoRender = null;
        let boletaPrefs = (() => {
            try {
                const raw = localStorage.getItem("b3_boleta_profit_prefs");
                return raw ? (JSON.parse(raw) || {}) : {};
            } catch (e) { return {}; }
        })();

        function boletaConfigAtivo(sym) {
            const u = String(sym || "").toUpperCase();
            if (u.startsWith("WIN") || u.startsWith("IND")) {
                return { min: 1, step: 1, def: 1, atalhos: [1, 2, 5, 10], unidLote: "ctr", ocoUnid: "pts", ocoMult: 1.0, slDef: 150, tpDef: 300, casasLote: 0 };
            }
            if (u.startsWith("WDO") || u.startsWith("DOL")) {
                return { min: 1, step: 1, def: 1, atalhos: [1, 2, 5, 10], unidLote: "ctr", ocoUnid: "pts", ocoMult: 1.0, slDef: 5, tpDef: 10, casasLote: 0 };
            }
            if (u === "BTCUSD") {
                return { min: 0.01, step: 0.01, def: 0.01, atalhos: [0.01, 0.02, 0.05, 0.1], unidLote: "lote", ocoUnid: "US$", ocoMult: 1.0, slDef: 250, tpDef: 500, casasLote: 2 };
            }
            if (u === "USTEC" || u === "US500" || u === "HK50") {
                return { min: 0.01, step: 0.01, def: 0.10, atalhos: [0.05, 0.10, 0.25, 0.50], unidLote: "lote", ocoUnid: "pts", ocoMult: 1.0, slDef: 20, tpDef: 40, casasLote: 2 };
            }
            if (u === "XAUUSD") {
                return { min: 0.01, step: 0.01, def: 0.01, atalhos: [0.01, 0.02, 0.05, 0.10], unidLote: "lote", ocoUnid: "US$", ocoMult: 1.0, slDef: 5, tpDef: 10, casasLote: 2 };
            }
            if (u.endsWith("JPY")) {
                return { min: 0.01, step: 0.01, def: 0.05, atalhos: [0.01, 0.05, 0.10, 0.50], unidLote: "lote", ocoUnid: "pips", ocoMult: 0.01, slDef: 10, tpDef: 20, casasLote: 2 };
            }
            return { min: 0.01, step: 0.01, def: 0.05, atalhos: [0.01, 0.05, 0.10, 0.50], unidLote: "lote", ocoUnid: "pips", ocoMult: 0.0001, slDef: 10, tpDef: 20, casasLote: 2 };
        }
        function salvarPrefsBoleta() {
            const sym = String(ativoSelecionado || "").toUpperCase();
            if (!sym) return;
            const loteEl = document.getElementById("bol-lote");
            const ocoEl = document.getElementById("bol-oco-on");
            const slEl = document.getElementById("bol-sl");
            const tpEl = document.getElementById("bol-tp");
            boletaPrefs[sym] = {
                lote: Number(loteEl ? loteEl.value : 0) || boletaConfigAtivo(sym).def,
                oco: Boolean(ocoEl && ocoEl.checked),
                sl: Number(slEl ? slEl.value : 0) || 0,
                tp: Number(tpEl ? tpEl.value : 0) || 0,
            };
            try { localStorage.setItem("b3_boleta_profit_prefs", JSON.stringify(boletaPrefs)); } catch (e) {}
        }
        function alternarBoletaProfit(forcar = null) {
            boletaAtiva = forcar === null ? !boletaAtiva : Boolean(forcar);
            try { localStorage.setItem("b3_boleta_profit_ativa", boletaAtiva ? "1" : "0"); } catch (e) {}
            const el = document.getElementById("boleta-profitchart");
            const btn = document.getElementById("btn-boleta-profit");
            if (el) el.classList.toggle("hidden", !boletaAtiva);
            if (btn) {
                btn.innerText = boletaAtiva ? "Boleta: ON" : "Boleta: OFF";
                btn.className = boletaAtiva
                    ? "px-2 py-1 text-[11px] font-semibold rounded bg-amber-500/20 text-amber-300 hover:opacity-90 cursor-pointer"
                    : "px-2 py-1 text-[11px] font-semibold rounded bg-[#2a2a2a] text-[#9aa0a6] hover:bg-[#3a3a3a] cursor-pointer";
            }
            if (boletaAtiva) atualizarBoletaProfit();
            setTimeout(() => {
                try {
                    const box = document.getElementById("yf-chart");
                    if (graficoPrincipal && box) graficoPrincipal.resize(box.clientWidth, box.clientHeight);
                    if (window.EstudosChart && window.EstudosChart.redesenhar) window.EstudosChart.redesenhar();
                } catch (e) {}
            }, 60);
        }
        function boletaStatus(txt, corCls = "text-[#9aa0a6]") {
            const el = document.getElementById("bol-status");
            if (el) { el.innerText = txt; el.className = `text-[9px] text-center ${corCls} min-h-[14px] leading-tight break-words`; }
        }
        function definirLoteBoleta(val) {
            const sym = String(ativoSelecionado || "").toUpperCase();
            const cfg = boletaConfigAtivo(sym);
            const inp = document.getElementById("bol-lote");
            let v = Number(String(val).replace(",", "."));
            if (!isFinite(v) || v < cfg.min) v = cfg.min;
            v = Math.round(v / cfg.step) * cfg.step;
            if (inp) inp.value = cfg.casasLote === 0 ? String(Math.round(v)) : v.toFixed(cfg.casasLote);
            salvarPrefsBoleta();
        }
        function ajustarLoteBoleta(mult) {
            const sym = String(ativoSelecionado || "").toUpperCase();
            const cfg = boletaConfigAtivo(sym);
            const inp = document.getElementById("bol-lote");
            const atual = Number(String(inp ? inp.value : cfg.def).replace(",", ".")) || cfg.def;
            definirLoteBoleta(atual + mult * cfg.step);
        }
        function preencherPrecoAtualBoleta() {
            const sym = String(ativoSelecionado || "").toUpperCase();
            const d = estado[sym] || {};
            const px = Number(d.last || d.bid || d.ask || 0);
            const inp = document.getElementById("bol-preco");
            if (inp && px > 0) inp.value = px.toFixed(casasDecimais(px));
        }
        function atualizarBoletaProfit() {
            const painel = document.getElementById("boleta-profitchart");
            if (!painel || !boletaAtiva) return;
            const sym = String(ativoSelecionado || "").toUpperCase();
            const cfg = boletaConfigAtivo(sym);
            const elAt = document.getElementById("bol-ativo");
            if (elAt) elAt.innerText = sym || "--";

            // Ao trocar de ativo, recarrega lote/OCO/atalhos daquele ativo
            if (sym && sym !== boletaAtivoRender) {
                boletaAtivoRender = sym;
                const pref = boletaPrefs[sym] || {};
                const inpL = document.getElementById("bol-lote");
                if (inpL) {
                    inpL.step = String(cfg.step);
                    inpL.min = String(cfg.min);
                    const lv = Number(pref.lote || cfg.def);
                    inpL.value = cfg.casasLote === 0 ? String(Math.round(lv)) : lv.toFixed(cfg.casasLote);
                }
                const unL = document.getElementById("bol-unid-lote");
                if (unL) unL.innerText = cfg.unidLote;
                const unOco = document.getElementById("bol-oco-unid");
                if (unOco) unOco.innerText = cfg.ocoUnid;
                const ocoEl = document.getElementById("bol-oco-on");
                if (ocoEl) ocoEl.checked = Boolean(pref.oco);
                const slEl = document.getElementById("bol-sl");
                if (slEl) slEl.value = String(pref.sl !== undefined ? pref.sl : cfg.slDef);
                const tpEl = document.getElementById("bol-tp");
                if (tpEl) tpEl.value = String(pref.tp !== undefined ? pref.tp : cfg.tpDef);
                const rap = document.getElementById("bol-lotes-rapidos");
                if (rap) {
                    rap.innerHTML = cfg.atalhos.map((v) => {
                        const lbl = cfg.casasLote === 0 ? String(v) : v.toFixed(cfg.casasLote);
                        return `<button type="button" onclick="definirLoteBoleta(${v})" class="boleta-btn-sec">${lbl}</button>`;
                    }).join("");
                }
                const pInp = document.getElementById("bol-preco");
                if (pInp) pInp.value = "";
            }

            // Cotacao Bid / Ask / Spread ao vivo
            const d = estado[sym] || {};
            const bid = Number(d.bid || d.last || 0);
            const ask = Number(d.ask || d.last || 0);
            const elAsk = document.getElementById("bol-ask");
            const elBid = document.getElementById("bol-bid");
            const elSp = document.getElementById("bol-spread");
            if (elAsk) elAsk.innerText = ask > 0 ? formatarPreco(ask, sym) : "--";
            if (elBid) elBid.innerText = bid > 0 ? formatarPreco(bid, sym) : "--";
            if (elSp) {
                if (bid > 0 && ask > 0 && ask >= bid) {
                    const diff = ask - bid;
                    const div = cfg.ocoMult > 0 ? cfg.ocoMult : 1;
                    elSp.innerText = `Spread: ${(diff / div).toFixed(div < 1 ? 1 : 2)} ${cfg.ocoUnid}`;
                } else {
                    elSp.innerText = "Spread: --";
                }
            }

            // Posicao MANUAL (magic === 0) e ordens pendentes manuais no MT5
            const posTodas = ((mt5Dados && mt5Dados.posicoes) || []).filter((p) => String(p.ativo || p.simbolo || "").toUpperCase() === sym);
            const posMan = posTodas.filter((p) => String(p.origem || "").toUpperCase() === "MANUAL" || Number(p.magic || 0) === 0);
            const posOutras = posTodas.filter((p) => !posMan.includes(p));
            const pendMan = ((mt5Dados && mt5Dados.ordens) || []).filter((o) => String(o.ativo || o.simbolo || "").toUpperCase() === sym && Number(o.magic || 0) === 0);

            let netVol = 0, somaC = 0, volC = 0, somaV = 0, volV = 0, pnlMan = 0;
            posMan.forEach((p) => {
                const v = Number(p.lote || 0);
                const px = Number(p.preco_entrada || 0);
                pnlMan += Number(p.lucro_usd || 0) + Number(p.swap_usd || 0);
                if (String(p.lado || "").toUpperCase() === "COMPRA") { netVol += v; volC += v; somaC += px * v; }
                else { netVol -= v; volV += v; somaV += px * v; }
            });
            const elQtd = document.getElementById("bol-pos-qtd");
            const elPm = document.getElementById("bol-pos-pm");
            const elPnl = document.getElementById("bol-pos-pnl");
            const elOutras = document.getElementById("bol-pos-outras");
            const elCanc = document.getElementById("bol-btn-canc");
            const moeda = moedaPerfil();

            if (elQtd) {
                if (Math.abs(netVol) < 1e-6 && !posMan.length) {
                    elQtd.innerText = "ZERADO";
                    elQtd.className = "text-[10px] font-extrabold text-slate-400";
                } else if (netVol > 0) {
                    elQtd.innerText = `+${netVol.toFixed(cfg.casasLote)} C`;
                    elQtd.className = "text-[10px] font-extrabold text-[#00c805]";
                } else if (netVol < 0) {
                    elQtd.innerText = `${netVol.toFixed(cfg.casasLote)} V`;
                    elQtd.className = "text-[10px] font-extrabold text-[#ff3b30]";
                } else {
                    elQtd.innerText = `HEDGE ${volC.toFixed(cfg.casasLote)}/${volV.toFixed(cfg.casasLote)}`;
                    elQtd.className = "text-[10px] font-extrabold text-amber-300";
                }
            }
            if (elPm) {
                if (netVol > 0 && volC > 0) elPm.innerText = formatarPreco(somaC / volC, sym);
                else if (netVol < 0 && volV > 0) elPm.innerText = formatarPreco(somaV / volV, sym);
                else elPm.innerText = "--";
            }
            if (elPnl) {
                elPnl.innerText = posMan.length ? formatarMoeda(pnlMan, 2, moeda) : "--";
                elPnl.className = `font-extrabold ${!posMan.length ? "text-slate-400" : (pnlMan >= 0 ? "text-[#00c805]" : "text-[#ff3b30]")}`;
            }
            if (elOutras) {
                if (posOutras.length) {
                    const pnlO = posOutras.reduce((a, p) => a + Number(p.lucro_usd || 0) + Number(p.swap_usd || 0), 0);
                    elOutras.classList.remove("hidden");
                    elOutras.innerText = `Robôs: ${posOutras.length} pos (${formatarMoeda(pnlO, 2, moeda)})`;
                } else {
                    elOutras.classList.add("hidden");
                }
            }
            if (elCanc) {
                elCanc.innerText = `CANC. PEND (${pendMan.length})`;
                elCanc.className = pendMan.length
                    ? "boleta-btn-sec w-full text-amber-300 border-amber-400/40"
                    : "boleta-btn-sec w-full opacity-60";
            }

            const listaEl = document.getElementById("bol-lista-abertas");
            if (listaEl) {
                const linhas = [];
                posMan.forEach((p) => {
                    const c = String(p.lado || "").toUpperCase() === "COMPRA";
                    const fl = Number(p.lucro_usd || 0) + Number(p.swap_usd || 0);
                    linhas.push(`<div class="boleta-item-row">
                        <span class="${c ? "text-[#00c805]" : "text-[#ff3b30]"} font-bold">${c ? "C" : "V"} ${Number(p.lote || 0).toFixed(cfg.casasLote)}</span>
                        <span class="text-slate-300 truncate">${formatarPreco(Number(p.preco_entrada || 0), sym)}</span>
                        <span class="${fl >= 0 ? "text-[#00c805]" : "text-[#ff3b30]"}">${formatarMoeda(fl, 2, moeda)}</span>
                        <button type="button" class="boleta-item-x" title="Fechar #${p.ticket}" onclick="boletaFecharTicket(${Number(p.ticket)})">×</button>
                    </div>`);
                });
                pendMan.forEach((o) => {
                    const c = String(o.tipo || "").toUpperCase().includes("BUY");
                    linhas.push(`<div class="boleta-item-row border border-dashed border-amber-500/40">
                        <span class="${c ? "text-[#00c805]" : "text-[#ff3b30]"}">${c ? "PEND C" : "PEND V"}</span>
                        <span class="text-amber-300 truncate">${formatarPreco(Number(o.preco_abertura || 0), sym)}</span>
                        <button type="button" class="boleta-item-x" title="Cancelar #${o.ticket}" onclick="boletaCancelarPendentes(${Number(o.ticket)})">×</button>
                    </div>`);
                });
                listaEl.innerHTML = linhas.join("");
            }
        }
        function boletaSetOcupada(on) {
            boletaOcupada = on;
            ["bol-btn-compra", "bol-btn-venda", "bol-btn-inv", "bol-btn-zer"].forEach((id) => {
                const b = document.getElementById(id);
                if (b) b.style.opacity = on ? "0.78" : "";
            });
        }
        const boletaFila = [];
        async function boletaPost(url, payload, msgOk) {
            if (boletaOcupada) {
                if (boletaFila.length < 5) {
                    boletaFila.push({ url, payload, msgOk });
                    boletaStatus(`Na fila (${boletaFila.length})...`, "text-amber-300");
                } else {
                    boletaStatus("Fila cheia, aguarde 1s...", "text-[#ff3b30]");
                }
                return;
            }
            boletaSetOcupada(true);
            boletaStatus("Enviando ao MT5...", "text-amber-300");
            const ctrl = new AbortController();
            const timerAbort = setTimeout(() => ctrl.abort(), 8000);
            try {
                const resp = await fetch(url, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(payload),
                    signal: ctrl.signal,
                });
                const dados = await resp.json().catch(() => ({}));
                if (!resp.ok) throw new Error(dados.detail || dados.erro || `HTTP ${resp.status}`);
                const txt = typeof msgOk === "function" ? msgOk(dados) : msgOk;
                boletaStatus(txt, "text-[#00c805]");
                adicionarLog("BOLETA", txt);
                // Atualiza grafico/boleta sem bloquear o proximo clique
                if (typeof atualizarGainsAtivos === "function") {
                    Promise.resolve(atualizarGainsAtivos()).catch(() => {});
                } else if (typeof atualizarBoletaProfit === "function") {
                    atualizarBoletaProfit();
                }
            } catch (e) {
                const msgErr = (e && e.name === "AbortError")
                    ? "Tempo esgotado (8s) aguardando resposta do MT5"
                    : (e && e.message) || e;
                const errTxt = `Erro: ${msgErr}`;
                boletaStatus(errTxt, "text-[#ff3b30]");
                adicionarLog("BOLETA", errTxt);
            } finally {
                clearTimeout(timerAbort);
                boletaSetOcupada(false);
                if (boletaFila.length > 0) {
                    const prox = boletaFila.shift();
                    boletaPost(prox.url, prox.payload, prox.msgOk);
                }
            }
        }
        async function boletaEnviarOrdem(lado, modo) {
            const sym = String(ativoSelecionado || "").toUpperCase();
            if (!sym) return;
            const cfg = boletaConfigAtivo(sym);
            const vol = Number(String((document.getElementById("bol-lote") || {}).value || "").replace(",", "."));
            if (!(vol > 0)) { boletaStatus("Informe um lote válido", "text-[#ff3b30]"); return; }
            const preco = modo === "PENDENTE"
                ? Number(String((document.getElementById("bol-preco") || {}).value || "").replace(",", "."))
                : 0;
            if (modo === "PENDENTE" && !(preco > 0)) {
                boletaStatus("Informe o preço pendente", "text-[#ff3b30]");
                return;
            }
            const ocoOn = Boolean((document.getElementById("bol-oco-on") || {}).checked);
            const slDist = ocoOn ? (Number(String((document.getElementById("bol-sl") || {}).value || "0").replace(",", ".")) || 0) * cfg.ocoMult : 0;
            const tpDist = ocoOn ? (Number(String((document.getElementById("bol-tp") || {}).value || "0").replace(",", ".")) || 0) * cfg.ocoMult : 0;
            salvarPrefsBoleta();
            await boletaPost(
                "/api/mt5/manual/ordem",
                { ativo: sym, lado, modo, volume: vol, preco, sl_dist: slDist, tp_dist: tpDist },
                (d) => `✓ ${d.tipo || d.lado} ${d.volume} @ ${formatarPreco(Number(d.preco || 0), sym)}`
            );
        }
        async function boletaZerarManual() {
            const sym = String(ativoSelecionado || "").toUpperCase();
            if (!sym) return;
            await boletaPost("/api/mt5/manual/zerar", { ativo: sym }, (d) => `✓ Zerado (${d.fechadas || 0} pos. man.)`);
        }
        async function boletaInverterManual() {
            const sym = String(ativoSelecionado || "").toUpperCase();
            if (!sym) return;
            const vol = Number(String((document.getElementById("bol-lote") || {}).value || "0").replace(",", ".")) || 0;
            await boletaPost("/api/mt5/manual/inverter", { ativo: sym, volume: vol }, (d) => `✓ Invertido → ${d.lado} ${d.volume} @ ${formatarPreco(Number(d.preco || 0), sym)}`);
        }
        async function boletaCancelarPendentes(ticket = 0) {
            const sym = String(ativoSelecionado || "").toUpperCase();
            if (!sym && !ticket) return;
            await boletaPost("/api/mt5/manual/cancelar", { ativo: sym, ticket: Number(ticket || 0) }, (d) => `✓ Canceladas: ${d.canceladas || 0}`);
        }
        async function boletaFecharTicket(ticket) {
            if (!(ticket > 0)) return;
            await boletaPost("/api/mt5/posicao/fechar", { ticket: Number(ticket) }, () => `✓ Posição #${ticket} fechada`);
        }

        // ---------- Init ----------
        window.addEventListener("b3-estudos-atualizados", () => {
            if (macdGraficoAtivo) agendarAtualizacaoMacdGrafico();
        });
        atualizarSeletorMercado();
        atualizarBotaoEspelharOrdens();
        atualizarBotaoMacdGrafico();
        alternarBoletaProfit(boletaAtiva);
        renderizarTimeframes();
        renderizarTiposGrafico();
        mostrarPagina("grafico");
        selecionarAtivo(ativosConhecidos[0] || (ehPerfilB3() ? "" : "USTEC"));
        const elGraficoPrincipal = document.getElementById("yf-chart");
        if (elGraficoPrincipal) elGraficoPrincipal.addEventListener("pointerdown", () => selecionarPainel(-1));
        const elBarraEstudos = document.getElementById("yf-studies-toolbar");
        if (elBarraEstudos) elBarraEstudos.addEventListener("pointerdown", () => selecionarPainel(-1));
        iniciarMultiGrafico();
        carregarSugestoesRenkoVisual();
        conectarWebSocket();
        setInterval(() => { if (boletaAtiva) atualizarBoletaProfit(); }, 500);
        setInterval(() => { atualizarFrescor(); atualizarMetricas(); renderizarSidebar(); atualizarGainsAtivos(); carregarAlertas(); if (document.getElementById("view-operacoes") && !document.getElementById("view-operacoes").classList.contains("hidden")) carregarOperacoes(); if (document.getElementById("view-eficiencia") && !document.getElementById("view-eficiencia").classList.contains("hidden")) carregarEficiencia(); if (document.getElementById("view-camadas") && !document.getElementById("view-camadas").classList.contains("hidden")) { carregarControlesAtivos(); carregarCamadas(); } }, 5000);
