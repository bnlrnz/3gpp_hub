{ self }:
{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.services."3gpp-hub";
  pkg = cfg.package;

  apps = map (
    app:
    lib.filterAttrs (_: value: value != null) {
      name = app.name;
      url = app.url;
      description = app.description;
      health_url = app.healthUrl;
      status_url = app.statusUrl;
      category = app.category;
      icon = app.icon;
      search_url = app.searchUrl;
    }
  ) cfg.apps;

  meetings = map (
    meeting:
    lib.filterAttrs (_: value: value != null) {
      name = meeting.name;
      start = meeting.start;
      end = meeting.end;
      url = meeting.url;
      description = meeting.description;
      location = meeting.location;
    }
  ) cfg.meetings;

  analyticsTools = map (
    tool:
    lib.filterAttrs (_: value: value != null) {
      name = tool.name;
      kind = tool.kind;
      # Prefer flake packages (3gpp_stats module): the source package's
      # share dir is the code tree, the python package provides bin/python3.
      repo = if tool.statsPackage != null then "${tool.statsPackage}/share/3gpp-stats" else tool.repo;
      python = if tool.pythonPackage != null then "${tool.pythonPackage}/bin/python3" else tool.python;
      data_dir = tool.dataDir;
      output_dir = tool.outputDir;
      timeout = tool.timeout;
    }
  ) cfg.analytics.tools;

  # Writable tool data dirs (meeting spreadsheets, portal cache, country
  # DB): the hub service must be able to (re)build the country DB there.
  analyticsDataDirs = lib.unique (
    lib.filter (dir: dir != null) (map (tool: tool.dataDir) cfg.analytics.tools)
  );

  # The single-tool stats data dir doubles as the gpp_stats data plane
  # (GPPSTATS_DATA_DIR/cache/db); see services.3gpp-stats in 3gpp_stats.
  statsDataDir = lib.findFirst (_: true) null analyticsDataDirs;

  actions = (lib.mapAttrs (
    _: action:
    lib.filterAttrs (_: value: value != null) {
      inherit (action)
        label
        description
        type
        job
        command
        cwd
        env
        timeout
        confirm
        url
        method
        body
        json
        headers
        ;
    }
  ) cfg.actions)
  // aisReportAction;

  # Manual AIS report job: downloads AIS N2 (always) and the
  # Verzeichnisse snapshot (once, unless refreshVerzeichnisse), ingests
  # AIS into the canonical SCAS DB and regenerates latest.md/latest.json
  # under <stateDir>/reports for the /ais-report page.
  aisReportJob =
    lib.optionalAttrs cfg.aisReport.enable {
      ais_report = {
        description = "Download AIS N2/Verzeichnisse PDFs, ingest AIS into the SCAS DB and regenerate the report";
        type = "command";
        schedule = "manual";
        command =
          [
            cfg.aisReport.python
            cfg.aisReport.script
            "--db"
            "${cfg.stateDir}/scas/scas.db"
            "--ais-dir"
            "${cfg.stateDir}/ais"
            "--out-dir"
            "${cfg.stateDir}/reports"
          ]
          ++ lib.optional cfg.aisReport.refreshVerzeichnisse "--refresh-verzeichnisse";
        timeout = cfg.aisReport.timeout;
      };
    };

  aisReportAction =
    lib.optionalAttrs cfg.aisReport.enable {
      ais_report = {
        label = "Generate AIS report";
        description = "Download AIS N2, ingest into the SCAS DB and regenerate the report";
        type = "job";
        job = "ais_report";
        confirm = true;
        timeout = cfg.aisReport.timeout;
      };
    };

  jobs =
    (lib.mapAttrs (
      _: job:
      lib.filterAttrs (_: value: value != null) {
        inherit (job)
          description
          type
          schedule
          command
          cwd
          env
          timeout
          downloader
          scas_list
          processor
          etsi_ingest
          etsi_python
          viewer_database
          ;
      }
    ) cfg.jobs)
    // aisReportJob;

  configFile = (pkgs.formats.toml { }).generate "3gpp-hub.toml" {
    server = {
      host = cfg.host;
      port = cfg.port;
    };
    state.dir = cfg.stateDir;
    inherit apps jobs;
    inventory = lib.filterAttrs (_: value: value != null) {
      spec_archive = cfg.inventory.specArchive;
      spec_catalog = cfg.inventory.specCatalog;
      spec_expected = cfg.inventory.specExpected;
      scas_expected = cfg.inventory.scasExpected;
    };
    watchlist = {
      inherit (cfg.watchlist) specs scas kinds;
    };
    analytics = {
      enabled = cfg.analytics.enable;
      max_runs = cfg.analytics.maxRuns;
      tools = analyticsTools;
    }
    // lib.optionalAttrs (cfg.analytics.cacheDir != null) {
      cache_dir = cfg.analytics.cacheDir;
    };
    auth = lib.filterAttrs (_: value: value != null) {
      operator_token_file = cfg.auth.operatorTokenFile;
      session_secret_file = cfg.auth.sessionSecretFile;
      cookie_secure = cfg.auth.cookieSecure;
    };
    inherit actions;
    notify = {
      enabled = cfg.notify.enable;
      host = cfg.notify.host;
      port = cfg.notify.port;
      starttls = cfg.notify.starttls;
      ssl = cfg.notify.ssl;
      username = cfg.notify.username;
      sender = cfg.notify.sender;
      recipients = cfg.notify.recipients;
      subject_prefix = cfg.notify.subjectPrefix;
    }
    // lib.optionalAttrs (cfg.notify.passwordFile != null) {
      password_file = cfg.notify.passwordFile;
    }
    // lib.optionalAttrs (cfg.meetings != [ ]) {
      inherit meetings;
    };
  };

  environment =
    lib.mapAttrsToList (name: value: "${name}=${value}") cfg.extraEnvironment
    ++ [
      "HOME=${cfg.stateDir}"
      "HUB_CONFIG=${configFile}"
    ]
    ++ lib.optional (statsDataDir != null) "GPPSTATS_DATA_DIR=${statsDataDir}"
    ++ lib.optional (statsDataDir != null) "GPPSTATS_RAW_DIR=${statsDataDir}/cache"
    ++ lib.optional (statsDataDir != null) "GPPSTATS_DB=${statsDataDir}/db/3gpp.sqlite";

  serviceConfig = {
    User = cfg.user;
    Group = cfg.group;
    WorkingDirectory = cfg.stateDir;
    Restart = "always";
    RestartSec = 3;
    UMask = "0027";
    NoNewPrivileges = true;
    PrivateTmp = true;
    ProtectHome = true;
    ProtectSystem = "full";
    ReadWritePaths = [ cfg.stateDir ] ++ analyticsDataDirs ++ cfg.extraReadWritePaths;
    Environment = environment;
  }
  // lib.optionalAttrs (cfg.environmentFile != null) {
    EnvironmentFile = cfg.environmentFile;
  };
in
{
  options.services."3gpp-hub" = {
    enable = lib.mkEnableOption "the 3GPP Hub landing page and update runner";

    package = lib.mkOption {
      type = lib.types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
      defaultText = lib.literalExpression "3gpp-hub.packages.\${pkgs.stdenv.hostPlatform.system}.default";
      description = "The 3GPP Hub package to run.";
    };

    host = lib.mkOption {
      type = lib.types.str;
      default = "127.0.0.1";
      description = "Address the hub binds to.";
    };

    port = lib.mkOption {
      type = lib.types.port;
      default = 8091;
      description = "TCP port the hub listens on.";
    };

    user = lib.mkOption {
      type = lib.types.str;
      default = "3gpp-hub";
      description = "User that runs the hub.";
    };

    group = lib.mkOption {
      type = lib.types.str;
      default = "3gpp-hub";
      description = "Group that owns the hub state.";
    };

    createUser = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Create the configured system user.";
    };

    createGroup = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Create the configured system group.";
    };

    stateDir = lib.mkOption {
      type = lib.types.str;
      default = "/var/lib/3gpp-hub";
      description = "Writable directory for job status and the canonical SCAS database.";
    };

    apps = lib.mkOption {
      type = lib.types.listOf (
        lib.types.submodule {
          options = {
            name = lib.mkOption {
              type = lib.types.str;
              description = "Display name of the application.";
            };
            url = lib.mkOption {
              type = lib.types.str;
              description = "Link target.";
            };
            description = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "One-line description shown under the name.";
            };
            healthUrl = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              description = "Health endpoint probed by the health page; defaults to url.";
            };
            statusUrl = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              description = "Optional /api/status manifest endpoint.";
            };
            category = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "Optional grouping label.";
            };
            icon = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "Optional icon under hub/static/, e.g. logos/spec-butler.svg.";
            };
            searchUrl = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              description = "Optional explicit endpoint used by the global /search page.";
            };
          };
        }
      );
      default = [ ];
      description = "Linked applications shown on the landing page and in the Tools menu.";
    };

    meetings = lib.mkOption {
      type = lib.types.listOf (
        lib.types.submodule {
          options = {
            name = lib.mkOption {
              type = lib.types.str;
              description = "Display name for the meeting window.";
            };
            start = lib.mkOption {
              type = lib.types.str;
              description = "Inclusive ISO date or datetime when the meeting window opens.";
            };
            end = lib.mkOption {
              type = lib.types.str;
              description = "Inclusive ISO date or datetime when the meeting window closes (date-only includes the whole day).";
            };
            url = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "Optional link to the meeting page or tool.";
            };
            description = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "Optional one-line meeting note.";
            };
            location = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "Optional meeting location.";
            };
          };
        }
      );
      default = [ ];
      description = "Optional meeting windows; an active window shows a banner on the Overview page.";
    };

    jobs = lib.mkOption {
      type = lib.types.attrsOf (
        lib.types.submodule {
          options = {
            description = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "One-line description shown next to the job.";
            };
            type = lib.mkOption {
              type = lib.types.enum [
                "command"
                "scas"
              ];
              default = "command";
              description = "Job implementation.";
            };
            schedule = lib.mkOption {
              type = lib.types.enum [
                "manual"
                "daily"
              ];
              default = "manual";
              description = "Whether the daily timer runs this job.";
            };
            command = lib.mkOption {
              type = lib.types.listOf lib.types.str;
              default = [ ];
              description = "Argv for a command job.";
            };
            cwd = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              description = "Working directory for a command job.";
            };
            env = lib.mkOption {
              type = lib.types.attrsOf lib.types.str;
              default = { };
              description = "Extra environment for a command job.";
            };
            timeout = lib.mkOption {
              type = lib.types.ints.positive;
              default = 3600;
              description = "Seconds before the job is stopped.";
            };
            downloader = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              description = "Path to spec_downloader.py for a scas job.";
            };
            scas_list = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              description = "Path to scas_list.txt for a scas job.";
            };
            processor = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              description = "Path to zip2database.py for a scas job.";
            };
            etsi_ingest = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              description = "Path to etsi_ingest.py for a scas job (optional).";
            };
            etsi_python = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              description = "Interpreter with pymupdf for etsi_ingest.py.";
            };
            viewer_database = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              description = "SCAS Browser database to compare against; divergence is reported, never reconciled.";
            };
          };
        }
      );
      default = { };
      description = "Update jobs exposed by the hub.";
    };

    notify = {
      enable = lib.mkEnableOption "mail on new document versions or failed jobs";
      host = lib.mkOption {
        type = lib.types.str;
        default = "localhost";
        description = "SMTP host.";
      };
      port = lib.mkOption {
        type = lib.types.port;
        default = 25;
        description = "SMTP port.";
      };
      starttls = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = "Issue STARTTLS before sending.";
      };
      ssl = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = "Use implicit TLS (SMTP_SSL).";
      };
      username = lib.mkOption {
        type = lib.types.str;
        default = "";
        description = "SMTP username. The password is read from HUB_SMTP_PASSWORD or passwordFile.";
      };
      passwordFile = lib.mkOption {
        type = lib.types.nullOr lib.types.path;
        default = null;
        description = "File containing the SMTP password. Use a sops secret path.";
      };
      sender = lib.mkOption {
        type = lib.types.str;
        default = "3gpp-hub@localhost";
        description = "Envelope From address.";
      };
      recipients = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ ];
        description = "Mail recipients for new-document and failure reports.";
      };
      subjectPrefix = lib.mkOption {
        type = lib.types.str;
        default = "[3GPP Hub]";
        description = "Subject prefix.";
      };
    };

    inventory = {
      specArchive = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "Directory of Spec Butler PDFs for inventory checks.";
      };
      specCatalog = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "Spec Butler spec_titles.json catalog.";
      };
      specExpected = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "Expected spec list, typically doc_list.txt.";
      };
      scasExpected = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "Expected SCAS document list, typically scas_list.txt.";
      };
    };

    watchlist = {
      specs = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ ];
        description = "Spec numbers that should trigger document mail.";
      };
      scas = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ ];
        description = "SCAS document numbers that should trigger document mail.";
      };
      kinds = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ ];
        description = "Optional event-kind filter for notifications.";
      };
    };

    analytics = {
      enable = lib.mkEnableOption "the cached statistics analytics surface";

      cacheDir = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "Analytics cache directory; defaults to <stateDir>/analytics.";
      };
      maxRuns = lib.mkOption {
        type = lib.types.ints.positive;
        default = 100;
        description = "Runs kept per analytics tool.";
      };
      tools = lib.mkOption {
        type = lib.types.listOf (
          lib.types.submodule {
            options = {
              name = lib.mkOption {
                type = lib.types.str;
                description = "Display name, also used as the URL slug.";
              };
              kind = lib.mkOption {
                type = lib.types.enum [ "sa3_stats" ];
                description = "Statistics project driving this tool (3gpp_stats, incl. the merged gpp_stats package).";
              };
              repo = lib.mkOption {
                type = lib.types.nullOr lib.types.str;
                default = null;
                description = "Checkout directory of the statistics project (containing stats.py). Required unless statsPackage is set.";
              };
              statsPackage = lib.mkOption {
                type = lib.types.nullOr lib.types.package;
                default = null;
                description = ''
                  3gpp_stats source package from its flake
                  (3gpp_stats.packages.<system>.stats). When set, repo is
                  derived as <statsPackage>/share/3gpp-stats and the
                  checkout is read-only in the Nix store.
                '';
              };
              pythonPackage = lib.mkOption {
                type = lib.types.nullOr lib.types.package;
                default = null;
                description = ''
                  Python environment package with the project's dependencies
                  (3gpp_stats.packages.<system>.default). When set, python
                  is derived as <pythonPackage>/bin/python3.
                '';
              };
              python = lib.mkOption {
                type = lib.types.nullOr lib.types.str;
                default = null;
                description = "Interpreter with the project's dependencies.";
              };
              dataDir = lib.mkOption {
                type = lib.types.nullOr lib.types.str;
                default = null;
                description = "Writable directory containing meeting spreadsheets, meetings.toml, portal cache/ and country DB (db/3gpp.sqlite). Managed by services.3gpp-stats in the 3gpp_stats flake.";
              };
              outputDir = lib.mkOption {
                type = lib.types.nullOr lib.types.str;
                default = null;
                description = "Existing output directory to import on first view.";
              };
              timeout = lib.mkOption {
                type = lib.types.ints.positive;
                default = 900;
                description = "Seconds before a generation run is stopped.";
              };
            };
          }
        );
        default = [ ];
        description = "Statistics tools exposed on the analytics page.";
      };
    };

    aisReport = {
      enable = lib.mkEnableOption "the manual AIS/NESAS report job (download PDFs, ingest AIS N2, regenerate the report for /ais-report)";

      script = lib.mkOption {
        type = lib.types.nullOr lib.types.path;
        default = null;
        description = "Path to ais_report_update.py from the scas_doc_processor flake package. Required when aisReport.enable is set.";
      };
      python = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = ''
          Interpreter with pymupdf available, used to run the AIS report
          script. Required when aisReport.enable is set.
        '';
      };
      refreshVerzeichnisse = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = ''
          Re-download the Verzeichnisse PDF on every run. The default
          keeps the first-downloaded snapshot in <stateDir>/ais, which
          defines the "old approved" baseline of the current review
          cycle; enable this to roll over to a newly published
          Verzeichnisse.
        '';
      };
      timeout = lib.mkOption {
        type = lib.types.ints.positive;
        default = 900;
        description = "Seconds before the AIS report job is stopped.";
      };
    };

    auth = {
      operatorTokenFile = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "File containing the operator token. Prefer environmentFile with HUB_OPERATOR_TOKEN instead.";
      };
      sessionSecretFile = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "File containing the Flask session secret; generated in stateDir when omitted.";
      };
      cookieSecure = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = "Set the Secure flag on the session cookie (enable behind TLS).";
      };
    };

    actions = lib.mkOption {
      type = lib.types.attrsOf (
        lib.types.submodule {
          options = {
            label = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "Button label; defaults to the action id.";
            };
            description = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "One-line explanation.";
            };
            type = lib.mkOption {
              type = lib.types.enum [
                "job"
                "command"
                "http"
              ];
              default = "command";
              description = "Action implementation.";
            };
            confirm = lib.mkOption {
              type = lib.types.bool;
              default = false;
              description = "Ask for confirmation before running.";
            };
            timeout = lib.mkOption {
              type = lib.types.ints.positive;
              default = 3600;
              description = "Seconds before the action is stopped.";
            };
            job = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              description = "Existing job id for type = job.";
            };
            command = lib.mkOption {
              type = lib.types.listOf lib.types.str;
              default = [ ];
              description = "Argv for type = command.";
            };
            cwd = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = null;
              description = "Working directory for type = command.";
            };
            env = lib.mkOption {
              type = lib.types.attrsOf lib.types.str;
              default = { };
              description = "Extra environment for type = command.";
            };
            url = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "Endpoint for type = http.";
            };
            method = lib.mkOption {
              type = lib.types.str;
              default = "POST";
              description = "HTTP method for type = http.";
            };
            body = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "Plain request body for type = http.";
            };
            json = lib.mkOption {
              type = lib.types.nullOr lib.types.attrs;
              default = null;
              description = "JSON body table for type = http.";
            };
            headers = lib.mkOption {
              type = lib.types.attrsOf lib.types.str;
              default = { };
              description = "Extra HTTP headers for type = http.";
            };
          };
        }
      );
      default = { };
      description = "Allow-listed operations surfaced on the actions page.";
    };

    daily = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Run the daily job timer.";
      };
      interval = lib.mkOption {
        type = lib.types.str;
        default = "daily";
        description = "systemd OnCalendar expression.";
      };
      randomizedDelaySec = lib.mkOption {
        type = lib.types.str;
        default = "1h";
        description = "Random delay added to the daily run.";
      };
    };

    extraPackages = lib.mkOption {
      type = lib.types.listOf lib.types.package;
      default = [ ];
      description = "Extra packages on the service PATH, for example python3 or libreoffice.";
    };

    extraReadWritePaths = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = "Additional writable paths for jobs that update other applications.";
    };

    extraEnvironment = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      description = "Additional environment variables for the service.";
    };

    environmentFile = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      description = "Optional environment file, for example a sops-rendered SMTP secret.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions =
      [
        {
          assertion = !cfg.aisReport.enable || (cfg.aisReport.script != null && cfg.aisReport.python != null);
          message = "services.3gpp-hub.aisReport: script and python are required when enabled.";
        }
        {
          assertion = !cfg.aisReport.enable || !(builtins.hasAttr "ais_report" cfg.jobs);
          message = "services.3gpp-hub.aisReport: do not also define jobs.ais_report manually; aisReport generates it.";
        }
        {
          assertion = !cfg.aisReport.enable || !(builtins.hasAttr "ais_report" cfg.actions);
          message = "services.3gpp-hub.aisReport: do not also define actions.ais_report manually; aisReport generates it.";
        }
      ]
      ++ lib.mapAttrsToList (name: job: {
        assertion =
          job.type != "scas" || (job.downloader != null && job.scas_list != null && job.processor != null);
        message = "services.3gpp-hub.jobs.${name}: scas jobs need downloader, scas_list and processor.";
      }) cfg.jobs
      ++ lib.mapAttrsToList (name: action: {
        assertion = action.type != "job" || (action.job != null && builtins.hasAttr action.job cfg.jobs);
        message = "services.3gpp-hub.actions.${name}: job actions need an existing job id.";
      }) cfg.actions
      ++ map (tool: {
        assertion = tool.repo != null || tool.statsPackage != null;
        message = "services.3gpp-hub.analytics.tools.${tool.name}: set repo or statsPackage (3gpp_stats flake source package).";
      }) cfg.analytics.tools;

    users.users.${cfg.user} = lib.mkIf cfg.createUser {
      isSystemUser = true;
      group = cfg.group;
      home = cfg.stateDir;
    };

    users.groups.${cfg.group} = lib.mkIf cfg.createGroup { };

    systemd.tmpfiles.rules = [
      "d ${cfg.stateDir} 0750 ${cfg.user} ${cfg.group} -"
      "d ${cfg.stateDir}/ais 0750 ${cfg.user} ${cfg.group} -"
      "d ${cfg.stateDir}/reports 0750 ${cfg.user} ${cfg.group} -"
      "d ${cfg.stateDir}/scas 0750 ${cfg.user} ${cfg.group} -"
    ];

    systemd.services."3gpp-hub" = {
      description = "3GPP Hub";
      wantedBy = [ "multi-user.target" ];
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      path = cfg.extraPackages;
      serviceConfig = serviceConfig // {
        ExecStart = "${pkg}/bin/3gpp-hub-serve --bind ${cfg.host}:${toString cfg.port} hub.wsgi:app";
      };
    };

    systemd.services."3gpp-hub-daily" = lib.mkIf cfg.daily.enable {
      description = "3GPP Hub daily checks and change digest";
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      path = cfg.extraPackages;
      serviceConfig = serviceConfig // {
        Type = "oneshot";
        Restart = "no";
        ExecStart = "${pkg}/bin/3gpp-hub -c ${configFile} daily";
      };
    };

    systemd.timers."3gpp-hub-daily" = lib.mkIf cfg.daily.enable {
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = cfg.daily.interval;
        Persistent = true;
        RandomizedDelaySec = cfg.daily.randomizedDelaySec;
      };
    };
  };
}
