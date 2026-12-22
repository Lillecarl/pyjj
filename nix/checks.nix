/*
  Conformance checks: the pyjj pytest suite -- unit tests plus the
  differential parity suite against real jj (pyjj/tests/parity) -- run
  here with the version-PINNED jj binary on PATH, so a store-built check
  can never silently compare against whatever jj happens to be installed.

  Both Python layers come in as real (non-editable) packages: `pyjj`
  propagated by `pyjj-cli`, exactly what a user's profile would contain.
  The check copies the pyjj project directory (pyproject.toml carries the
  pytest config, notably anyio's auto mode) into a writable build dir and
  runs pytest there; `pyjj` resolves from site-packages, never from the
  source tree sitting next to the tests.
*/
{
  lib,
  runCommand,
  python3,
  pyjj,
  pyjj-cli,
  pyjjui,
  jj,
  gitMinimal,
  openssh,
  pyrefly,
  ruff,
}:

let
  pythonEnv = python3.withPackages (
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
    ]
  );

  # Impure pytest args passthrough for human workflow:
  #   PYTEST_ARGS="-k test_absorb -xvs" nix build --impure --file . checks.pyjj-conformance
  # or via the `tests` app:
  #   PYTEST_ARGS="-k test_absorb -q" nix run --impure --file . tests
  # In pure evaluation (CI, no --impure) builtins.getEnv returns "" and the
  # default "-q" is used, so existing `nix build --file . checks.pyjj-conformance`
  # stays pure and hermetic.
  pytestArgs = builtins.getEnv "PYTEST_ARGS";
  pytestArgsStr = if pytestArgs == "" then "-q" else pytestArgs;
in
{
  pyjj-conformance =
    runCommand "pyjj-conformance"
      {
        nativeBuildInputs = [
          pythonEnv
          jj
          # The clone/remote fixtures seed bare Git remotes through the real
          # `git` binary; minimal is enough -- no perl-based extras needed.
          gitMinimal
          # The signing tests generate a throwaway key via ssh-keygen.
          openssh
        ];
        # Pin the comparison binary explicitly rather than trusting PATH order.
        env.PYJJ_PARITY_JJ = "${lib.getExe jj}";
      }
      ''
        export HOME="$TMPDIR/home"
        export PYTHONDONTWRITEBYTECODE=1
        mkdir -p "$HOME"

        cp -r ${./../pyjj} ./proj
        chmod -R u+w ./proj
        cd ./proj

        # shellcheck disable=SC2086
        pytest tests ${pytestArgsStr}
        touch "$out"
      '';

  # Types and lint, against the packages as built: pyjj_bindings brings its
  # generated stub. pyjj and the binding's Python are strict; the CLI and
  # the TUI take pyrefly's default preset (see each pyproject.toml).
  pyjj-lint =
    let
      lintEnv = python3.withPackages (_: [
        pyjj-cli
        pyjjui
      ]);
    in
    runCommand "pyjj-lint"
      {
        nativeBuildInputs = [
          pyrefly
          ruff
        ];
      }
      ''
        mkdir -p src/pyjj-bindings
        cp -r ${./../pyjj} src/pyjj
        cp -r ${./../pyjj-cli} src/pyjj-cli
        cp -r ${./../pyjjui} src/pyjjui
        cp -r ${./../pyjj-bindings/python} src/pyjj-bindings/python
        cp ${./../pyjj-bindings/fix_stub.py} src/pyjj-bindings/fix_stub.py
        cp ${./../pyjj-bindings/pyproject.toml} src/pyjj-bindings/pyproject.toml
        chmod -R u+w ./src
        cd ./src
        check() {
          (cd "$1" && pyrefly check --python-interpreter-path ${lintEnv}/bin/python3 --summary=none)
        }
        check pyjj
        check pyjj-cli
        check pyjjui
        ruff check --no-cache pyjj/pyjj pyjj-bindings/python pyjj-bindings/fix_stub.py
        # A redefined test never runs, and nothing else reports it.
        ruff check --no-cache --select F pyjj/tests pyjj-cli/src pyjjui/src
        touch "$out"
      '';
}
