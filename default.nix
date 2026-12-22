/*
  Classic (non-flake) entry point for this repo's Nix outputs, evaluated via
  flake-compatish (nix/compat.nix) instead of `nix build .#foo` / `nix
  develop .#foo` -- flakes copy the entire source tree into the store as one
  unit before evaluating anything, on every invocation. Each project here
  (pyjj-bindings/, pyjj/, pyjj-cli/, pyjjui/) is its own self-contained `src`
  (no shared monorepo source filter to keep in sync), so editing one project
  never busts another's build cache regardless of evaluation strategy -- but
  avoiding the flake store-copy still keeps iteration fast and `nix-shell`
  cheap to enter.

  Usage (never `nix build .#foo` / `nix develop .#foo` -- see AGENTS.md):

    nix-build -A pyjjui
    nix build --file . pyjjui
    nix-shell -A shells.default   # fast Rust loop for pyjj-bindings
    nix-shell -A shells.pyjjui    # editable-install Python dev loop

  flake.nix exists only to pin inputs and produce flake.lock for
  nix/compat.nix to read directly -- it has no packages/devShells outputs of
  its own (no `nix build .#foo` / `nix develop .#foo` here). This file is the
  single source of truth for what gets built.
*/
let
  flake = import ./nix/compat.nix;
in
{
  inputs ? flake.inputs,
  system ? builtins.currentSystem,
  pkgs ? import inputs.nixpkgs { inherit system; },
  # What `pyjj version` names as its source. A fetched tree has no `.git`,
  # so a consumer locking this repo passes its input's `rev`. A checkout
  # reads git's HEAD, which jj keeps at `@-` in a colocated repo: the base
  # of the build, without any working-copy changes on top.
  rev ?
    let
      head = ./.git/HEAD;
      text = pkgs.lib.removeSuffix "\n" (builtins.readFile head);
    in
    if builtins.pathExists head && builtins.match "[0-9a-f]{40}" text != null then text else null,
}:
let
  inherit (pkgs) lib;

  # The reference `jj` CLI, pinned to the release matching pyjj-bindings'
  # jj-lib crate pin (flake.nix input `jj-vcs`) -- never the machine's own
  # `jj`. Conformance tests (pyjj/tests/parity) drive this against
  # pyjj-built repos so both sides of a comparison speak the same release.
  # Built from jj-vcs's own `default.nix` with the given `pkgs`, not its
  # flake's `packages`, which instantiate a nixpkgs and a nightly toolchain
  # of their own. jj's `rust-version` has to fit `pkgs.rustc`.
  jj = pkgs.callPackage "${inputs.jj-vcs}/default.nix" {
    gitRev = inputs.jj-vcs.rev or null;
  };

  pyprojectLib = import ./nix/pyproject.nix {
    pyproject-nix-src = inputs.pyproject-nix;
    inherit lib;
  };

  pyjj-bindings = pkgs.callPackage ./pyjj-bindings/package.nix { };
  pyjj = pkgs.callPackage ./pyjj/package.nix {
    inherit pyjj-bindings;
    inherit (pyprojectLib) renderPyproject;
  };
  argparse2mcp = pkgs.python3.pkgs.callPackage "${inputs.argparse2mcp}/package.nix" { };
  pyjj-cli = pkgs.callPackage ./pyjj-cli/package.nix {
    inherit pyjj pyjjui argparse2mcp rev;
    inherit (pyprojectLib) renderPyproject;
  };
  pyjjui = pkgs.callPackage ./pyjjui/package.nix {
    inherit pyjj;
    inherit (pyprojectLib) renderPyproject;
  };

  # Store-built conformance runs: the pyjj pytest suite (unit + parity vs
  # real jj) with the pinned `jj` on PATH. See nix/checks.nix.
  checks = pkgs.callPackage ./nix/checks.nix {
    inherit pyjj pyjj-cli pyjjui jj;
  };

  # The Python API documentation, HTML. Autodoc imports pyjj, so the
  # build needs the real package. The examples it includes run in the
  # test suite (pyjj/tests/test_docs_examples.py), not here.
  docs =
    pkgs.runCommand "pyjj-docs"
      {
        nativeBuildInputs = [
          (pkgs.python3.withPackages (ps: [
            pyjj
            ps.sphinx
            ps.furo
          ]))
        ];
      }
      ''
        sphinx-build --fail-on-warning --keep-going --builder html ${./pyjj/docs} "$out"
      '';

  # Human-workable impure test runner for `PYTEST_ARGS="..." nix run --file . tests`
  # (and `PYTEST_ARGS="..." nix run --impure --file . tests`). Unlike
  # `checks.pyjj-conformance` (store-built, runs at build time in a sandbox),
  # this is a live `nix run` app that executes pytest directly on the working
  # tree with the pinned `jj` on PATH, so you can filter with `-k`, `-xvs`, etc.
  # without the `nix build` sandbox indirection. Both `PYTEST_ARGS` env var and
  # CLI args are forwarded:
  #   PYTEST_ARGS="-k test_absorb -xvs" nix run --file . tests
  #   nix run --file . tests -- -k test_absorb -q
  #   PYTEST_ARGS="-k test_absorb" nix build --impure --file . checks.pyjj-conformance
  tests =
    let
      pythonEnv = pkgs.python3.withPackages (
        ps: [
          pyjj
          pyjj-cli
          ps.pytest
          ps.anyio
          # `pyjj.aio` promises trio as well as asyncio; its tests run on both.
          ps.trio
          # `cli_surface` reads `jj util markdown-help` with a real
          # CommonMark parser rather than by matching lines.
          ps.markdown-it-py
          # The suite is almost all subprocess wait, so it parallelises well.
          ps.pytest-xdist
          # The DOT tests read graphs back with the same library that
          # writes them, rather than asserting on graphviz's whitespace.
          ps.pygraphviz
        ]
      );
      # Eval-time impure passthrough so `nix build --impure` can also bake args.
      impureArgs = builtins.getEnv "PYTEST_ARGS";
    in
    pkgs.writeShellApplication {
      name = "tests";
      runtimeInputs = [
        pythonEnv
        jj
        pkgs.gitMinimal
        pkgs.openssh
      ]
      ++ lib.optional pkgs.stdenv.hostPlatform.isLinux pkgs.bubblewrap;
      text = ''
        export PYJJ_PARITY_JJ="${lib.getExe jj}"
        export PYTHONDONTWRITEBYTECODE=1
        # Isolate HOME like checks.nix does (parity suite suppresses machine config)
        if [ -z "''${HOME:-}" ]; then
          # Assign before export: shellcheck SC2155 rejects the one-liner,
          # because it masks mktemp's exit status.
          HOME="$(mktemp -d)"
          export HOME
          mkdir -p "$HOME"
        fi
        # Prefer runtime PYTEST_ARGS; fall back to eval-time impure args if present.
        extraArgs="${impureArgs}"
        if [ -n "''${PYTEST_ARGS:-}" ]; then
          extraArgs="''${PYTEST_ARGS}"
        fi
        if [ -n "''${extraArgs:-}" ]; then
          # shellcheck disable=SC2086
          exec pytest pyjj/tests ''${extraArgs} "$@"
        else
          exec pytest pyjj/tests -q "$@"
        fi
      '';
    };

  shells = {
    # Fast local loop for pyjj-bindings (the compiled Rust extension): plain
    # nixpkgs stable rustc/cargo (pyjj-bindings needs edition 2024 /
    # rustc >=1.97.1 -- see `rust-version` in pyjj-bindings/Cargo.toml,
    # which current nixpkgs stable already ships -- no rust-overlay
    # nightly pin needed here, unlike jj's own Rust workspace).
    #
    #   nix-shell -A shells.default
    #   maturin develop -m pyjj-bindings/Cargo.toml
    default = pkgs.mkShell {
      name = "pyjj-bindings";
      packages = with pkgs; [
        cargo
        rustc
        rustfmt
        clippy
        pkg-config
        maturin
        python3
      ];
      shellHook = ''
        unset PYTHONPATH
      '';
    };

    # Editable-install dev loop for pyjj/pyjj-cli/pyjjui: source edits under
    # pyjj/, pyjj-cli/src/, pyjjui/src/ take effect immediately (no
    # PYTHONPATH, no reinstall, no Nix rebuild) via a PEP-660 editable
    # `.pth` shim pointed at $GIT_ROOT (see nix/pyproject.nix's docs on
    # renderEditablePyproject for why `root` has to be a real, non-store
    # path). pyjj-bindings (the compiled Rust extension) is *not* editable
    # here -- use `shells.default` + `maturin develop` for that, then
    # re-enter this shell to pick up the freshly built extension.
    pyjjui =
      let
        inherit (pyprojectLib) renderEditablePyproject;

        pyjjEditable = pkgs.python3.pkgs.mkPythonEditablePackage (renderEditablePyproject {
          projectRoot = ./pyjj;
          root = "$GIT_ROOT/pyjj";
          python = pkgs.python3;
          pythonPackages = pkgs.python3.pkgs // {
            inherit pyjj-bindings;
          };
        });

        pyjjCliEditable = pkgs.python3.pkgs.mkPythonEditablePackage (renderEditablePyproject {
          projectRoot = ./pyjj-cli;
          root = "$GIT_ROOT/pyjj-cli/src";
          python = pkgs.python3;
          pythonPackages = pkgs.python3.pkgs // {
            pyjj = pyjjEditable;
            pyjjui = pyjjuiEditable;
          };
        });

        pyjjuiEditable = pkgs.python3.pkgs.mkPythonEditablePackage (renderEditablePyproject {
          projectRoot = ./pyjjui;
          root = "$GIT_ROOT/pyjjui/src";
          python = pkgs.python3;
          pythonPackages = pkgs.python3.pkgs // {
            pyjj = pyjjEditable;
          };
        });

        pythonEnv = pkgs.python3.withPackages (
          ps:
          pyjjEditable.dependencies
          ++ pyjjCliEditable.dependencies
          ++ pyjjuiEditable.dependencies
          ++ [
            pyjjEditable
            pyjjCliEditable
            pyjjuiEditable
            ps.pytest
            ps.pytest-textual-snapshot
            ps.textual-dev
            # For pyjjui/tools/screenshot.py's SVG->PNG conversion -- cairosvg
            # specifically, not resvg: resvg's SVG parser rejects Rich's
            # clip-path syntax and silently drops all text.
            ps.cairosvg
          ]
        );
      in
      pkgs.mkShell {
        name = "pyjjui";
        packages = [ pythonEnv jj ];
        shellHook = ''
          export GIT_ROOT="$(git rev-parse --show-toplevel)"
          unset PYTHONPATH
        '';
      };
  };
in
{
  inherit
    pkgs
    lib
    flake
    shells
    jj
    checks
    docs
    tests
    ;
  inherit
    pyjj-bindings
    pyjj
    pyjj-cli
    pyjjui
    ;
  default = pyjjui;
  shell = shells.default;
}
