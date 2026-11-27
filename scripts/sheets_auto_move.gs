/**
 * Automação Google Sheets (Apps Script) — Vagas LinkedIn
 *
 * O que faz na aba "Pendentes e Novas":
 * - Coluna A ("Concluído" = TRUE):
 *   1. Atualiza "Status" (Coluna J) para "Aplicado"
 *   2. Pinta a linha inteira de verde (#C8E6C9)
 *   3. Move automaticamente para o topo da aba "Histórico (Aplicadas)"
 *
 * - Coluna B ("Rejeitado" = TRUE):
 *   1. Abre um modal (caixa de texto) perguntando o motivo da rejeição
 *      - Se clicar em "Cancelar" ou fechar o modal: desmarca "Rejeitado" e mantém a vaga
 *      - Se clicar em "OK": grava o motivo na Coluna Q ("Motivo da Rejeição")
 *   2. Atualiza "Status" (Coluna J) para "Rejeitado"
 *   3. Pinta a linha inteira de vermelho (#FFCDD2)
 *   4. Move automaticamente para o topo da aba "Histórico (Rejeitadas)"
 *
 *   Na próxima execução da rotina de busca, o agente importa todos
 *   os motivos da aba "Histórico (Rejeitadas)" e evita vagas similares.
 *
 * COMO INSTALAR (apenas 1 vez):
 * 1. Abra Extensões -> Apps Script na planilha.
 * 2. Apague o código antigo, cole este código completo e salve (Ctrl/Cmd + S).
 * 3. No seletor de funções no topo, escolha `instalarAutomacao` e clique em "Executar".
 * 4. Aceite as permissões solicitadas pelo Google. Pronto!
 *
 * IMPORTANTE: A função se chama `aoEditarPlanilha` (e NÃO `onEdit`) de propósito,
 * para rodar exclusivamente pelo gatilho instalável — evitando execução duplicada
 * e permitindo abrir o modal `ui.prompt()`.
 */

const ABA_PENDENTES = "Pendentes e Novas";
const ABA_HISTORICO = "Histórico (Aplicadas)";
const ABA_REJEITADAS = "Histórico (Rejeitadas)";
const COL_CONCLUIDO = 1; // Coluna A
const COL_REJEITADO = 2; // Coluna B
const COL_EMPRESA = 5;   // Coluna E
const COL_CARGO = 6;     // Coluna F
const COL_STATUS = 10;   // Coluna J
const COL_MOTIVO = 17;   // Coluna Q ("Motivo da Rejeição")
const COR_VERDE = "#C8E6C9";
const COR_TEXTO_VERDE = "#1B5E20";
const COR_VERMELHO = "#FFCDD2";
const COR_TEXTO_VERMELHO = "#B71C1C";

function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu("Vagas LinkedIn")
    .addItem("Rejeitar vaga selecionada (com motivo)", "rejeitarLinhaSelecionada")
    .addItem("Concluir vaga selecionada", "concluirLinhaSelecionada")
    .addSeparator()
    .addItem("Configurar caixas de seleção", "configurarCaixasDeSelecao")
    .addToUi();
}

/**
 * Gatilho instalável onEdit (configurado automaticamente por `instalarAutomacao()`).
 */
function aoEditarPlanilha(e) {
  if (!e || !e.range) return;
  const sheet = e.range.getSheet();
  if (sheet.getName() !== ABA_PENDENTES) return;

  const row = e.range.getRow();
  const col = e.range.getColumn();
  if (row <= 1) return;
  if (e.range.getValue() !== true) return;
  if (col !== COL_CONCLUIDO && col !== COL_REJEITADO) return;

  const isConcluido = col === COL_CONCLUIDO;
  if (isConcluido) {
    _moverLinha(e.source, sheet, row, true, "");
  } else {
    _rejeitarComModal(e.source, sheet, row);
  }
}

/**
 * Opção pelo menu "Vagas LinkedIn -> Rejeitar vaga selecionada (com motivo)".
 * Útil como alternativa direta ao clique na caixa de seleção.
 */
function rejeitarLinhaSelecionada() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = ss.getActiveSheet();
  if (sheet.getName() !== ABA_PENDENTES) {
    SpreadsheetApp.getUi().alert("Selecione uma vaga na aba '" + ABA_PENDENTES + "'.");
    return;
  }
  const row = sheet.getActiveCell().getRow();
  if (row <= 1) {
    SpreadsheetApp.getUi().alert("Selecione a linha de uma vaga (linha 2 em diante).");
    return;
  }
  sheet.getRange(row, COL_REJEITADO).setValue(true);
  _rejeitarComModal(ss, sheet, row);
}

function concluirLinhaSelecionada() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = ss.getActiveSheet();
  if (sheet.getName() !== ABA_PENDENTES) {
    SpreadsheetApp.getUi().alert("Selecione uma vaga na aba '" + ABA_PENDENTES + "'.");
    return;
  }
  const row = sheet.getActiveCell().getRow();
  if (row <= 1) {
    SpreadsheetApp.getUi().alert("Selecione a linha de uma vaga (linha 2 em diante).");
    return;
  }
  sheet.getRange(row, COL_CONCLUIDO).setValue(true);
  _moverLinha(ss, sheet, row, true, "");
}

function _rejeitarComModal(ss, sheet, row) {
  const empresa = String(sheet.getRange(row, COL_EMPRESA).getValue() || "").trim();
  const cargo = String(sheet.getRange(row, COL_CARGO).getValue() || "").trim();
  const motivoAtual = String(sheet.getRange(row, COL_MOTIVO).getValue() || "").trim();

  let motivo = motivoAtual;
  try {
    const ui = SpreadsheetApp.getUi();
    const titulo = "Motivo da Rejeição";
    const mensagem =
      "Vaga: " + (cargo || "Sem cargo") + (empresa ? " — " + empresa : "") + "\n\n" +
      "Digite o motivo da rejeição (ex.: salário baixo, muito longe, exige requisito específico, setor/cargo não interessa).\n" +
      "Esse motivo será usado nas próximas buscas para evitar vagas parecidas:";

    const resp = ui.prompt(titulo, mensagem, ui.ButtonSet.OK_CANCEL);
    const btn = resp.getSelectedButton();

    // Se cancelou ou fechou o modal no X, desfaz a marcação
    if (btn !== ui.Button.OK) {
      sheet.getRange(row, COL_REJEITADO).setValue(false);
      return;
    }

    const digitado = String(resp.getResponseText() || "").trim();
    if (digitado) {
      motivo = digitado;
    }
  } catch (err) {
    // Fallback (ex.: edição pelo app mobile onde ui.prompt não é suportado)
    ss.toast(
      "Vaga movida para 'Histórico (Rejeitadas)'. Você pode digitar o motivo na coluna 'Motivo da Rejeição' (Coluna Q).",
      "Rejeição registrada",
      6
    );
  }

  _moverLinha(ss, sheet, row, false, motivo);
}

function _moverLinha(ss, sheet, row, isConcluido, motivoRejeicao) {
  const targetTabName = isConcluido ? ABA_HISTORICO : ABA_REJEITADAS;
  const newStatus = isConcluido ? "Aplicado" : "Rejeitado";
  const bgHex = isConcluido ? COR_VERDE : COR_VERMELHO;
  const fgHex = isConcluido ? COR_TEXTO_VERDE : COR_TEXTO_VERMELHO;

  const targetSheet = ss.getSheetByName(targetTabName);
  if (!targetSheet) return;

  const lastCol = Math.max(sheet.getLastColumn(), COL_MOTIVO);
  const rowRange = sheet.getRange(row, 1, 1, lastCol);

  // Garante exclusividade entre Concluído e Rejeitado
  if (isConcluido) {
    sheet.getRange(row, COL_REJEITADO).setValue(false);
  } else {
    sheet.getRange(row, COL_CONCLUIDO).setValue(false);
    if (motivoRejeicao) {
      sheet.getRange(row, COL_MOTIVO).setValue(motivoRejeicao);
    }
  }

  // Atualiza Status e cor da linha
  sheet.getRange(row, COL_STATUS).setValue(newStatus);
  rowRange.setBackground(bgHex);
  sheet.getRange(row, COL_STATUS).setFontColor(fgHex).setFontWeight("bold");
  SpreadsheetApp.flush();
  Utilities.sleep(300);

  // Move a linha para o topo (linha 2) da aba de destino
  targetSheet.insertRowAfter(1);
  const destRange = targetSheet.getRange(2, 1, 1, lastCol);
  rowRange.copyTo(destRange);
  destRange.setBackground(bgHex);
  targetSheet.getRange(2, COL_CONCLUIDO).insertCheckboxes().setValue(isConcluido);
  targetSheet.getRange(2, COL_REJEITADO).insertCheckboxes().setValue(!isConcluido);

  // Remove da aba Pendentes e Novas
  sheet.deleteRow(row);
}

function configurarCaixasDeSelecao() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  [ABA_PENDENTES, ABA_HISTORICO, ABA_REJEITADAS].forEach((nome) => {
    const sh = ss.getSheetByName(nome);
    if (!sh) return;
    const lastRow = sh.getLastRow();
    if (lastRow > 1) {
      sh.getRange(2, COL_CONCLUIDO, lastRow - 1, 2).insertCheckboxes();
    }
  });
}

/**
 * Execute esta função UMA VEZ no editor do Apps Script para ativar o modal automático ao marcar Rejeitado.
 */
function instalarAutomacao() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  // Remove gatilhos anteriores para evitar execução duplicada
  ScriptApp.getProjectTriggers().forEach((t) => {
    const fn = t.getHandlerFunction();
    if (fn === "aoEditarPlanilha" || fn === "onEdit") {
      ScriptApp.deleteTrigger(t);
    }
  });

  ScriptApp.newTrigger("aoEditarPlanilha")
    .forSpreadsheet(ss)
    .onEdit()
    .create();

  configurarCaixasDeSelecao();
  ss.toast("Automação com modal de motivo de rejeição instalada com sucesso!", "Vagas LinkedIn", 6);
}
