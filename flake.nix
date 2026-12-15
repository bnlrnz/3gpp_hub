{
  description = "3GPP Hub - landing page and scheduled updates for the 3GPP tools";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs =
    { self, nixpkgs }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f system nixpkgs.legacyPackages.${system});
    in
    {
      packages = forAllSystems (
        system: pkgs:
        let
          runtimePython = pkgs.python312.withPackages (ps: [
            ps.flask
            ps.gunicorn
            ps.markdown
          ]);

          hub = pkgs.stdenv.mkDerivation {
            pname = "3gpp-hub";
            version = "0.1.0";
            src = self;

            nativeBuildInputs = [ pkgs.makeWrapper ];
            dontConfigure = true;
            dontBuild = true;

            installPhase = ''
              runHook preInstall

              mkdir -p $out/share/3gpp-hub
              cp -r hub pyproject.toml README.md $out/share/3gpp-hub/

              makeWrapper ${runtimePython}/bin/gunicorn $out/bin/3gpp-hub-serve \
                --add-flags "--chdir $out/share/3gpp-hub --pythonpath $out/share/3gpp-hub --workers 1 --threads 4"

              makeWrapper ${runtimePython}/bin/python $out/bin/3gpp-hub \
                --add-flags "-m hub" \
                --prefix PYTHONPATH : "$out/share/3gpp-hub"

              runHook postInstall
            '';

            meta = with pkgs.lib; {
              description = "Landing page and scheduled updates for the 3GPP tools";
              homepage = "https://github.com/bnlrnz/3gpp_hub";
              mainProgram = "3gpp-hub";
              platforms = systems;
            };
          };
        in
        {
          default = hub;
          inherit hub;
        }
      );

      apps = forAllSystems (system: _: {
        default = {
          type = "app";
          program = "${self.packages.${system}.default}/bin/3gpp-hub";
          meta.description = "Run the 3GPP Hub landing page";
        };
      });

      devShells = forAllSystems (
        system: pkgs:
        let
          python = pkgs.python312.withPackages (ps: [
            ps.flask
            ps.gunicorn
            ps.markdown
            ps.pytest
            ps.ruff
          ]);
        in
        {
          default = pkgs.mkShell {
            packages = [ python ];
            shellHook = ''
              echo "3GPP Hub development shell"
              echo "  Python: $(python --version 2>&1)"
              echo "  Run:    python -m hub -c config.toml serve"
              echo "  Daily:  python -m hub -c config.toml daily"
              echo "  Test:   pytest"
            '';
          };
        }
      );

      checks = forAllSystems (
        system: pkgs:
        let
          python = pkgs.python312.withPackages (ps: [
            ps.flask
            ps.markdown
            ps.pytest
          ]);
        in
        {
          default = pkgs.runCommand "3gpp-hub-tests" { nativeBuildInputs = [ python ]; } ''
            cp -r ${self}/. .
            chmod -R u+w .
            pytest -q
            mkdir -p $out
          '';
        }
      );

      nixosModules.default = import ./nix/module.nix { inherit self; };

      formatter = forAllSystems (system: pkgs: pkgs.nixfmt);
    };
}
