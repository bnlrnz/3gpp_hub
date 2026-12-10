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

  apps = cfg.apps;

  jobs = lib.mapAttrs (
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
        viewer_database
        ;
    }
  ) cfg.jobs;

  configFile = (pkgs.formats.toml { }).generate "3gpp-hub.toml" {
    server = {
      host = cfg.host;
      port = cfg.port;
    };
    state.dir = cfg.stateDir;
    inherit apps jobs;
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
    };
  };

  environment = lib.mapAttrsToList (name: value: "${name}=${value}") cfg.extraEnvironment
    ++ [
      "HOME=${cfg.stateDir}"
      "HUB_CONFIG=${configFile}"
    ];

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
    ReadWritePaths = [ cfg.stateDir ] ++ cfg.extraReadWritePaths;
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
          };
        }
      );
      default = [ ];
      description = "Applications shown on the landing page.";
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
    assertions = lib.mapAttrsToList (name: job: {
      assertion =
        job.type != "scas" || (job.downloader != null && job.scas_list != null && job.processor != null);
      message = "services.3gpp-hub.jobs.${name}: scas jobs need downloader, scas_list and processor.";
    }) cfg.jobs;

    users.users.${cfg.user} = lib.mkIf cfg.createUser {
      isSystemUser = true;
      group = cfg.group;
      home = cfg.stateDir;
    };

    users.groups.${cfg.group} = lib.mkIf cfg.createGroup { };

    systemd.tmpfiles.rules = [
      "d ${cfg.stateDir} 0750 ${cfg.user} ${cfg.group} -"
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
      description = "3GPP Hub daily checks and digest";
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
