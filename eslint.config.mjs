export default [
  {
    files: ["scripts/easy_apply_open.js", "scripts/js/*.js"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "script",
      globals: {
        document: "readonly",
        window: "readonly",
        DOMParser: "readonly",
        fetch: "readonly",
        setTimeout: "readonly",
        URL: "readonly",
        console: "readonly",
        __INPUT_JSON__: "readonly",
        __FINISH_CFG_JSON__: "readonly",
      },
    },
    rules: {
      "no-undef": "error",
      "no-unused-vars": ["error", { argsIgnorePattern: "^_" }],
      "no-redeclare": "error",
      "no-unreachable": "error",
      "eqeqeq": ["error", "always"],
    },
  },
  {
    files: ["scripts/sheets_auto_move.gs"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "script",
      globals: {
        SpreadsheetApp: "readonly",
        ScriptApp: "readonly",
        LockService: "readonly",
        Utilities: "readonly",
      },
    },
    rules: {
      "no-undef": "error",
      "no-unused-vars": [
        "error",
        {
          varsIgnorePattern: "^(onOpen|aoEditarPlanilha|rejeitarLinhaSelecionada|concluirLinhaSelecionada|configurarCaixasDeSelecao|instalarAutomacao)$",
          argsIgnorePattern: "^_",
        },
      ],
      "no-redeclare": "error",
      "no-unreachable": "error",
      "eqeqeq": ["error", "always"],
    },
  },
];
