{ pkgs ? import <nixpkgs> {} }:
let
  python = pkgs.python312.withPackages (ps: with ps; [ flask pytest ]);
in
pkgs.mkShell {
  packages = [ python ];
  shellHook = ''
    echo "3GPP Hub development shell"
    echo "  Python: $(python --version 2>&1)"
    echo "  Run:    python -m hub -c config.toml serve"
    echo "  Daily:  python -m hub -c config.toml daily"
    echo "  Test:   pytest"
  '';
}
