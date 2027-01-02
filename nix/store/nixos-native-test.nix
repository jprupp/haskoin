# The test nixos-native of haskoin-store's scripts/release-tests
# (docs/testing.md there): the NixOS module of the flake (nixos-native.nix),
# the store, its node and Valkey as services of the machine with no pod, built
# into a plain bootable NixOS 26.11 qcow2 disk image (nixos-native-image) that
# runs with standard QEMU — no nixos-test-driver needed.
#
# The machine has regtest of Bitcoin, from one line of its configuration.
# The test proves, in order (nixos-native-test.sh):
#
#   1. The three services and their target run as haskoin-store; 101
#      blocks mined make the store healthy (/health) and a block more
#      reaches it (/block/best). The API, the node's RPC and its peers'
#      port are on 127.0.0.1 alone, Valkey and ZeroMQ on Unix sockets.
#   2. After a real reboot all is back by itself, at the same height.
#   3. Layout 2: a Redis elsewhere (a Valkey of nixpkgs on a port, the
#      specialisation redis): no Valkey of the module runs, and the store
#      is healthy at the same height, its keys in the other Valkey.
#   4. Layout 3: the store alone (the specialisation alone), following a
#      node that the module does not run, by its RPC URL, its ZeroMQ on a
#      port and its blocks folder, with the Redis of 3: healthy at that
#      node's height.
#   5. The module's lines removed (the specialisation removed) and a
#      switch: everything stops, and the data stays.
#   6. Listed without enable, a network starts nothing (by evaluation).
{ self, nixpkgs, pkgs, bitcoind }:

let
  inherit (pkgs) lib;

  # the node of layout 3, which the module does not run: another data
  # folder, other ports, ZeroMQ on a port, a user and a password
  external = pkgs.writeText "external-bitcoin.conf" ''
    regtest=1
    [regtest]
    server=1
    listen=0
    rpcport=18600
    rpcuser=haskoin
    rpcpassword=test-only
    coinstatsindex=1
    disablewallet=1
    zmqpubhashblock=tcp://127.0.0.1:28600
    zmqpubsequence=tcp://127.0.0.1:28600
  '';

  # 6. (at evaluation) a network that is listed without enable has no units
  listed = (nixpkgs.lib.nixosSystem {
    system = pkgs.stdenv.hostPlatform.system;
    modules = [ self.nixosModules.default {
      services.haskoin-store.networks.btcreg = { };
      boot.loader.grub.enable = false;
      fileSystems."/" = { device = "none"; fsType = "tmpfs"; };
      system.stateVersion = "26.11";
    } ];
  }).config.systemd.services;
  guard =
    if !(listed ? haskoin-btcreg-store) then true
    else throw "nixos-native: a network without enable starts services";

  testRunner = pkgs.writeShellScript "nixos-native-test" ''
    export EXTERNAL_CONF="${external}"
    ${builtins.readFile ./nixos-native-test.sh}
  '';

  sys = nixpkgs.lib.nixosSystem {
    system = pkgs.stdenv.hostPlatform.system;
    modules = [
      self.nixosModules.default
      "${nixpkgs}/nixos/modules/profiles/qemu-guest.nix"
      ({ lib, pkgs, ... }: {
        boot.loader.grub.enable = true;
        boot.loader.grub.device = "/dev/vda";
        boot.kernelParams = [ "console=ttyS0" ];
        fileSystems."/" = {
          device = "/dev/disk/by-label/nixos";
          fsType = "ext4";
          autoResize = true;
        };
        system.stateVersion = "26.11";
        networking.hostName = "haskoin-nixos";
        documentation.enable = false;
        documentation.nixos.enable = false;
        documentation.man.enable = false;
        documentation.doc.enable = false;
        documentation.info.enable = false;

        # the one line of a user's configuration
        services.haskoin-store.networks.btcreg.enable = true;

        environment.systemPackages = [ pkgs.curl pkgs.jq pkgs.valkey pkgs.iproute2 pkgs.procps pkgs.sudo bitcoind ];

        systemd.services.cells-job = {
          description = "Haskoin self-contained NixOS VM test";
          wantedBy = [ "multi-user.target" ];
          after = [ "network-online.target" ];
          wants = [ "network-online.target" ];
          restartIfChanged = false;
          stopIfChanged = false;
          path = [
            pkgs.bash pkgs.coreutils pkgs.curl pkgs.jq pkgs.valkey pkgs.iproute2
            pkgs.procps pkgs.gnugrep pkgs.gnused pkgs.gawk pkgs.systemd pkgs.util-linux
            pkgs.sudo bitcoind
          ];
          serviceConfig = {
            Type = "simple";
            ExecStart = "${testRunner}";
          };
        };

        specialisation.redis.configuration = {
          services.redis.package = pkgs.valkey;
          services.redis.servers.elsewhere = {
            enable = true;
            port = 6379;
            bind = "127.0.0.1";
            settings = {
              maxmemory = "256mb";
              maxmemory-policy = "volatile-lru";
            };
          };
          systemd.services.haskoin-btcreg-store.after = [ "redis-elsewhere.service" ];
          systemd.services.haskoin-btcreg-store.wants = [ "redis-elsewhere.service" ];
          services.haskoin-store.networks.btcreg.redis = "redis://127.0.0.1:6379";
        };

        specialisation.alone.configuration = {
          services.redis.package = pkgs.valkey;
          services.redis.servers.elsewhere = {
            enable = true;
            port = 6379;
            bind = "127.0.0.1";
            settings = {
              maxmemory = "256mb";
              maxmemory-policy = "volatile-lru";
            };
          };
          systemd.services.haskoin-btcreg-store.after = [ "redis-elsewhere.service" ];
          systemd.services.haskoin-btcreg-store.wants = [ "redis-elsewhere.service" ];
          systemd.services.external-node = {
            wantedBy = [ "multi-user.target" ];
            serviceConfig = {
              User = "haskoin-store";
              StateDirectory = "external-node";
              ExecStart = "${bitcoind}/bin/bitcoind -conf=${external} -datadir=/var/lib/external-node";
            };
          };
          services.haskoin-store.networks.btcreg = {
            enable = true;
            redis = "redis://127.0.0.1:6379";
            node.rpc = "http://haskoin:test-only@127.0.0.1:18600/";
            node.blocks = "/var/lib/external-node/regtest/blocks";
          };
        };

        specialisation.removed.configuration = {
          services.haskoin-store.networks = lib.mkForce { };
        };
      })
    ];
  };
in
assert guard;
import "${nixpkgs}/nixos/lib/make-disk-image.nix" {
  inherit pkgs lib;
  config = sys.config;
  name = "haskoin-store-nixos-native-image";
  format = "qcow2";
  diskSize = "auto";
  additionalSpace = "1024M";
  partitionTableType = "legacy";
  copyChannel = false;
}
