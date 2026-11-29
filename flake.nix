{
  description = "qutebrowser - a keyboard-driven, vim-like browser based on Python and Qt";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  # The scriptlets and redirect resources which rules of adblock lists can
  # use are taken from uBlock Origin. The lists start to use new ones soon
  # after uBlock Origin got them, so this should be updated every now and
  # then, with "nix flake update ublock-origin".
  inputs.ublock-origin = {
    url = "github:gorhill/uBlock";
    flake = false;
  };

  outputs =
    {
      self,
      nixpkgs,
      ublock-origin,
    }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});

      # Our own Python bindings for Brave's adblock engine, bundled with the
      # scriptlets of uBlock Origin.
      quteAdblock =
        ps:
        let
          inherit (ps) pkgs;
        in
        ps.buildPythonPackage {
          pname = "qute-adblock";
          version = (fromTOML (builtins.readFile ./rust/qute-adblock/Cargo.toml)).package.version;
          pyproject = true;

          src = ./rust/qute-adblock;
          cargoDeps = pkgs.rustPlatform.importCargoLock {
            lockFile = ./rust/qute-adblock/Cargo.lock;
          };

          nativeBuildInputs = [
            pkgs.rustPlatform.cargoSetupHook
            pkgs.rustPlatform.maturinBuildHook
            pkgs.nodejs
          ];

          preBuild = ''
            node scriptlets.mjs ${ublock-origin} > python/qute_adblock/scriptlets.json
          '';

          # The Rust tests, what uses the bindings is tested with qutebrowser.
          preInstallCheck = ''
            cargo test --release --offline --no-default-features
          '';
          pythonImportsCheck = [ "qute_adblock" ];

          meta = {
            description = "Python bindings for Brave's adblock engine, as used by qutebrowser";
            license = pkgs.lib.licenses.gpl3Plus;
          };
        };

      # Runtime Python dependencies, shared by the package and the dev shell.
      pythonDeps =
        ps: with ps; [
          jinja2
          pyyaml
          pyqt6
          pyqt6-webengine
          # Optional
          pygments
          (quteAdblock ps)
        ];

      # The end-to-end tests need pytest-bdd 8 or newer, nixpkgs only has 7.
      pureWheel =
        ps:
        {
          pname,
          version,
          hash,
          dependencies,
        }:
        ps.buildPythonPackage {
          inherit pname version dependencies;
          format = "wheel";
          src = ps.fetchPypi {
            inherit version hash;
            pname = builtins.replaceStrings [ "-" ] [ "_" ] pname;
            format = "wheel";
            dist = "py3";
            python = "py3";
          };
        };

      gherkinOfficial =
        ps:
        pureWheel ps {
          pname = "gherkin-official";
          version = "42.0.1";
          hash = "sha256-a/KRcz0SZxLrFn9vdb5Xkx3YucnrYG3igBPzZpAH7AY=";
          dependencies = [ ps.typing-extensions ];
        };

      pytestBdd =
        ps:
        pureWheel ps {
          pname = "pytest-bdd";
          version = "9.0.0";
          hash = "sha256-5AejYdige/99N98q4L+T5rNULtV+LGu4m6RreGrHmE4=";
          dependencies = [
            ps.mako
            ps.parse
            ps.parse-type
            ps.pytest
            ps.typing-extensions
            ps.packaging
            (gherkinOfficial ps)
          ];
        };

      # What the test suite and the linters need on top of pythonDeps.
      devDeps =
        ps: with ps; [
          pytest
          pytest-qt
          pytest-mock
          (pytestBdd ps)
          pytest-benchmark
          pytest-instafail
          pytest-rerunfailures
          pytest-xdist
          pytest-xvfb
          hypothesis
          beautifulsoup4
          cheroot
          flask
          pillow
          tldextract
          flake8
          vulture
          pylint
        ];

      devPython = pkgs: pkgs.python3.withPackages (ps: pythonDeps ps ++ devDeps ps);

      # Qt from nixpkgs only finds its plugins through this variable.
      qtPluginPath =
        pkgs:
        pkgs.lib.makeSearchPath pkgs.qt6.qtbase.qtPluginPrefix [
          pkgs.qt6.qtbase
          pkgs.qt6.qtwayland
          pkgs.qt6.qtsvg
        ];

      # A check which runs a command in a copy of the source tree.
      mkCheck =
        pkgs: name: command:
        pkgs.stdenvNoCC.mkDerivation {
          name = "qutebrowser-${name}";
          src = self;
          nativeBuildInputs = [
            (devPython pkgs)
            pkgs.dbus
            pkgs.git
          ];
          dontConfigure = true;
          QTWEBENGINE_RESOURCES_PATH = "${pkgs.qt6.qtwebengine}/resources";
          QT_PLUGIN_PATH = qtPluginPath pkgs;
          buildPhase = ''
            runHook preBuild
            export HOME=$TMPDIR/home XDG_RUNTIME_DIR=$TMPDIR/runtime
            mkdir -p "$HOME" "$XDG_RUNTIME_DIR"
            chmod 700 "$XDG_RUNTIME_DIR"
            ${command}
            runHook postBuild
          '';
          installPhase = "touch $out";
        };

      version =
        pkgs:
        let
          init = builtins.readFile ./qutebrowser/__init__.py;
          match = builtins.match ".*__version__ = \"([^\"]+)\".*" init;
        in
        "${builtins.head match}+${self.shortRev or self.dirtyShortRev or "dirty"}";
    in
    {
      packages = forAllSystems (pkgs: {
        default = self.packages.${pkgs.stdenv.hostPlatform.system}.qutebrowser;

        qutebrowser = pkgs.python3.pkgs.buildPythonApplication {
          pname = "qutebrowser";
          version = version pkgs;
          pyproject = true;

          src = self;

          build-system = [ pkgs.python3.pkgs.setuptools ];
          dependencies = pythonDeps pkgs.python3.pkgs;

          nativeBuildInputs = [
            pkgs.qt6.wrapQtAppsHook
            pkgs.asciidoc
          ];

          buildInputs = [
            pkgs.qt6.qtbase
            pkgs.qt6.qtwayland
            pkgs.qt6.qtsvg
          ];

          # In-app documentation for :help
          preBuild = ''
            python3 scripts/asciidoc2html.py
          '';

          postInstall = ''
            install -Dm644 misc/org.qutebrowser.qutebrowser.desktop \
              -t "$out/share/applications"
            install -Dm644 misc/org.qutebrowser.qutebrowser.appdata.xml \
              -t "$out/share/metainfo"
            for i in 16 24 32 48 64 128 256 512; do
              install -Dm644 "qutebrowser/icons/qutebrowser-''${i}x$i.png" \
                "$out/share/icons/hicolor/''${i}x$i/apps/qutebrowser.png"
            done
            install -Dm644 qutebrowser/icons/qutebrowser.svg \
              "$out/share/icons/hicolor/scalable/apps/qutebrowser.svg"
          '';


          # Wrap only once, via the Python wrapper.
          dontWrapQtApps = true;
          preFixup = ''
            makeWrapperArgs+=(
              "''${qtWrapperArgs[@]}"
              # qutebrowser can't locate these inside the Nix store by itself.
              --set-default QTWEBENGINE_RESOURCES_PATH "${pkgs.qt6.qtwebengine}/resources"
            )
          '';

          # The tests are run by the "tests" check below instead.
          doCheck = false;
          pythonImportsCheck = [ "qutebrowser" ];

          meta = {
            description = "Keyboard-focused browser with a minimal GUI";
            homepage = "https://www.qutebrowser.org/";
            license = pkgs.lib.licenses.gpl3Plus;
            mainProgram = "qutebrowser";
            platforms = systems;
          };
        };
      });

      apps = forAllSystems (pkgs: {
        default = {
          type = "app";
          program = pkgs.lib.getExe self.packages.${pkgs.stdenv.hostPlatform.system}.qutebrowser;
        };
      });

      # `nix flake check` runs the unit tests and the linters.
      checks = forAllSystems (pkgs: {
        # Not using pytest-xdist, as some tests depend on running in order.
        tests = mkCheck pkgs "tests" ''
          export QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software
          dbus-run-session --config-file=${pkgs.dbus}/share/dbus-1/session.conf -- \
            python3 -m pytest -p no:cacheprovider tests/unit
        '';
        flake8 = mkCheck pkgs "flake8" "python3 -m flake8 qutebrowser tests scripts";
        pylint = mkCheck pkgs "pylint" ''
          export PYTHONPATH=$PWD/scripts/dev/pylint_checkers
          python3 -m pylint scripts qutebrowser --reports=no
          python3 scripts/dev/run_pylint_on_tests.py "$PWD" --reports=no
        '';
        vulture = mkCheck pkgs "vulture" ''
          QT_QPA_PLATFORM=offscreen PYTHONPATH=$PWD python3 scripts/dev/run_vulture.py
        '';
        misc = mkCheck pkgs "misc" ''
          # misc_checks.py lists the files to check via git.
          git init --quiet && git add --all
          for check in vcs spelling pyqt-imports vim-modelines; do
            python3 scripts/dev/misc_checks.py "$check"
          done
        '';
      });

      # Run straight from the working tree: `nix develop -c python3 -m qutebrowser`
      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell {
          packages = [
            (devPython pkgs)
            pkgs.asciidoc
            pkgs.dbus
          ];

          QTWEBENGINE_RESOURCES_PATH = "${pkgs.qt6.qtwebengine}/resources";
          QT_PLUGIN_PATH = qtPluginPath pkgs;
        };
      });
    };
}
