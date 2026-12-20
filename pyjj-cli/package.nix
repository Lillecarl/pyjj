{
  lib,
  python3,
  pyjj,
  pyjjui,
  argparse2mcp,
  renderPyproject,
  installShellFiles,
  # Source revision `pyjj version` reports; null prints none.
  rev ? null,
}: let
  attrs = renderPyproject {
    projectRoot = ./.;
    python = python3;
    pythonPackages = python3.pkgs // {inherit pyjj pyjjui argparse2mcp;};
    # `pyjj arrange` opens pyjjui's arrange screen; `pyjj mcp` serves
    # the CLI as MCP tools.
    extras = ["tui" "mcp"];
  };

  # Pure text generator from the argcomplete dependency: prints the shellcode
  # registering a command name with argcomplete's protocol. Its bash/zsh
  # outputs are byte-identical (one ZSH_VERSION-aware script whose leading
  # "#compdef" line is the zsh site-functions convention), so one invocation
  # serves both shells; fish gets its own dedicated template.
  register-python-argcomplete =
    python3.pkgs.argcomplete
    + "/bin/register-python-argcomplete";
in
  python3.pkgs.buildPythonPackage (attrs
    // {
      doCheck = false;
      # Shell completion goes where nixpkgs conventions put it so any config
      # installing this package picks it up with no extra wiring:
      #   bash: share/bash-completion/completions/pyjj (lazy-loaded on first TAB)
      #   zsh:  share/zsh/site-functions/_pyjj         (compinit)
      #   fish: share/fish/vendor_completions.d/pyjj.fish
      nativeBuildInputs = (attrs.nativeBuildInputs or []) ++ [installShellFiles];
      postInstall = ''
        installShellCompletion --cmd pyjj \
          --bash <(${register-python-argcomplete} pyjj) \
          --zsh <(${register-python-argcomplete} pyjj) \
          --fish <(${register-python-argcomplete} --shell fish pyjj)
        # Agent skill, FHS layout per NixOS/nixpkgs#547426:
        #   share/skills/<pname>/<skill>/SKILL.md
        # `skill_dir.txt` records that directory inside the installed
        # package, so `pyjj skill path` finds it without guessing at
        # prefixes (a combined Python env never merges `share/`).
        mkdir -p $out/share/skills/pyjj-cli
        cp -r skills/. $out/share/skills/pyjj-cli/
        echo "$out/share/skills/pyjj-cli" > \
          "$(toPythonPath "$out")/pyjj_cli/skill_dir.txt"
      ''
      + lib.optionalString (rev != null) ''
        echo ${lib.escapeShellArg rev} > "$(toPythonPath "$out")/pyjj_cli/build_rev.txt"
      '';
      meta =
        attrs.meta
        // {
          description = "Python CLI for Jujutsu VCS using pyjj bindings";
          homepage = "https://github.com/jj-vcs/jj";
          license = lib.licenses.asl20;
          mainProgram = "pyjj";
        };
    })
