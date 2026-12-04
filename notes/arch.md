# Arch Notes

```sh
# keyboard/locale settings
loadkeys dvorak
sudo localectl set-x11-keymap us pc105 dvorak terminate:ctrl_alt_bksp,caps:escape,grp:rwin_toggle

# disable [community*] repos in pacman.conf
sudo sed -i '/^\[community/,+1s/^/#/' /etc/pacman.conf

# update keyring
sudo pacman -Syy archlinux-keyring

# if there is an issue with the above
sudo rm -rf /etc/pacman.d/gnupg
sudo pacman-key --init
sudo pacman-key --populate archlinux

# full upgrade
sudo pacman -Syyuu
sudo reboot

# base development packages (perl, git, ...)
sudo pacman -Sy base-devel git nano

# install reflector, set countries, generate mirrorlist
sudo pacman -Sy reflector
sudo perl -pi -e 's/^(# )?--country.*/--country Indonesia,Singapore/' /etc/xdg/reflector/reflector.conf
sudo systemctl enable --now reflector.timer
sudo reflector @/etc/xdg/reflector/reflector.conf

# disable debug packages, enable color
sudo perl -pi -e 's/^(OPTIONS=.+) debug(.*)/\1 !debug\2/' /etc/makepkg.conf
sudo perl -pi -e 's/^#Color/Color/' /etc/pacman.conf

# install yay
mkdir ~/src
cd ~/src/ && git clone https://aur.archlinux.org/yay.git
cd ~/src/yay && makepkg -si

# switch to linux-lts (systemd)
yay -S linux-lts linux-lts-headers
sudo perl -pi -e 's%/(vmlinuz|initramfs)-linux(\.img)?$%/\1-linux-lts\2%' /boot/loader/entries/arch.conf
sudo systemctl reboot
yay -Rs linux
yay -Rs linux-headers

# switch to linux (grub)
yay -S linux-lts linux-lts-headers
yay -Rs linux
yay -Rs linux-headers
sudo grub-mkconfig -o /boot/grub/grub.cfg
sudo systemctl reboot

# grow partition
yay -S cloud-guest-utils
sudo growpart /dev/sda 3
sudo btrfs filesystem resize max /

# fix dns issues
sudo rm -f /etc/resolv.conf
sudo ln -sf ../run/systemd/resolve/stub-resolv.conf /etc/resolv.conf
sudo mkdir /etc/systemd/resolved.conf.d
echo | sudo tee /etc/systemd/resolved.conf.d/dns_servers.conf << END
[Resolve]
DNS=1.1.1.1 8.8.8.8
FallbackDNS=1.0.0.1 8.8.4.4
DNSOverTLS=true
DNSSEC=true
Domains=~.
END
sudo systemctl restart systemd-resolved.service

# keep HOME + SSH_AUTH_SOCK variables during sudo
echo 'Defaults env_keep+="SSH_AUTH_SOCK HOME"' | sudo tee -a /etc/sudoers.d/env

# add user
sudo useradd -m -G wheel,adm -s /bin/bash <username>
# add ssh keys
cat $HOME/.ssh/id_ed25519.pub |wl-copy
echo "$KEY" |tee -a ~/.ssh/authorized_keys

# usual tools
yay -S  \
  bash-completion git-delta man-db \
  lvm2 dmidecode nvme-cli \
  mtr btop htop wget curl nmap whois ldns rsync inetutils jq 7zip openbsd-netcat \
  bat less lesspipe rlwrap \
  neovim nvimpager nodejs npm
sudo ln -s ./nvim /usr/bin/vi
sudo ln -s ./nvim /usr/bin/vim

# system services
yay -S \
  plocate cronie nftables
sudo systemctl enable --now \
  plocate-updatedb.timer \
  cronie.service \
  nftables.service

# increase swap
sudo swapoff /swap/swapfile
sudo rm /swap/swapfile
sudo btrfs filesystem mkswapfile --size 4G /swap/swapfile
sudo swapon /swap/swapfile

# change hostname and timezone
sudo hostnamectl hostname <hostname>
sudo timedatectl set-timezone Asia/Jakarta

# other
yay -S \
  qemu-full qemu-desktop qemu-user-static qemu-user-static-binfmt quickemu-git \
  mingw-w64-gcc \
  podman slirp4netns \
  tailscale \
  iv-cli libvips \
  tor tmux weechat \
  libsixel neofetch \
  yt-dlp

# database
yay -S \
  usql \
  postgresql mariadb-clients oracle-instantclient-sqlplus \
  unixodbc

# misc development
yay -S \
  zig vlang odin rustup ruby \
  ruby-bundler pnpm

# default rust toolchain
rustup default stable

# pam ssh auth (needs rust/cargo -- see above)
yay -S \
  pam-ssh-agent

# nvidia
yay -S \
  nvidia-dkms nvidia-utils lib32-nvidia-utils

# fonts
yay -S \
  noto-fonts \
  noto-fonts-emoji \
  noto-fonts-extra \
  ttf-cascadia-code-nerd \
  ttf-cascadia-mono-nerd \
  ttf-dejavu \
  ttf-envy-code-r \
  ttf-ibm-plex \
  ttf-ibmplex-mono-nerd \
  ttf-inconsolata-lgc-nerd \
  ttf-inconsolata-nerd \
  ttf-jetbrains-mono \
  ttf-liberation \
  ttf-nerd-fonts-symbols-common \
  ttf-nerd-fonts-symbols-mono \
  ttf-noto-nerd \
  ttf-roboto \
  ttf-ubuntu-font-family \
  ttf-ubuntu-mono-nerd \
  ttf-ubuntu-nerd \
  adobe-source-code-pro-fonts \
  cantarell-fonts

# desktop
yay -S \
  tela-circle-icon-theme-purple \
  adw-gtk-theme \
  sway swaybg swayidle swaylock waybar foot \
  xorg-xlsclients \
  xsel wl-clipboard \
  wofi mako copyq gsimplecal \
  grim slurp pngquant wf-recorder satty \
  ghostty alacritty wezterm kitty \
  gnome-terminal gnome-tweaks vlc \
  firefox google-chrome webcord steam \
  plexamp-appimage

# casting a screen region to a chromecast (cast/cast.sh)
# wf-recorder + slurp are installed above; the outline needs the layer-shell bits
yay -S \
  python-pipx \
  python-gobject \
  gtk4-layer-shell
pipx install catt
# the tv connects back to this machine to fetch the stream, so the nftables
# input chain must accept tcp from the tv's ip (policy drop otherwise)

# tv control (cast/cast-tv.py): cast.sh wakes the samsung frame out of art mode
# before casting and puts it back in art mode afterwards. the frame refuses cast
# connections in art mode and wake-on-lan does not work on it, so this uses its
# local remote api (websocket on 8002; the library is a thin wrapper, not rest).
# needs a venv with samsungtvws, and a one-time pairing: run status and accept
# the "Allow" prompt on the tv (the token lands in ~/.config/cast/samsung-token,
# 0600; it can control the tv, keep it out of git).
python -m venv ~/.local/share/cast/venv
~/.local/share/cast/venv/bin/pip install samsungtvws
~/.local/share/cast/venv/bin/python ~/src/shell-config/cast/cast-tv.py <tv ip> status
# cast.sh -T skips tv control entirely

# art for the frame (cast/frame-art.py): fetch public-domain / open-access paintings
# (met, cleveland, wikimedia commons), fit them to exactly 3840x2160 and upload.
# uses the same venv and pairing token as above; also needs ffmpeg.
# the tv ignores metadata in image files and shows only the date sent with the upload,
# so the painting's year is sent as the date and --caption burns "title - artist, year"
# into a corner (frosted vignette, bottom right). slideshow intervals are limited to
# a few values (3, 15, 60 minutes).
cast/frame-art.py search met "Van Gogh"
cast/frame-art.py batch cast/classics.txt --caption   # 90+ curated works, resumable
cast/frame-art.py slideshow on --minutes 3   # the tv's own timer: does not advance on this Frame
# so rotate from this machine instead: any interval, shuffled, and it pauses whenever the tv
# is not in art mode (a cast, or someone watching). try it with systemd-run, or install
# cast/frame-art-rotate.service (instructions in the file) to start it at login:
systemd-run --user --unit=frame-art-rotate --setenv=FRAME_TV_IP=<tv ip> \
  ~/.local/share/cast/venv/bin/python ~/src/shell-config/cast/frame-art.py rotate --minutes 5

# cast.sh serves the stream over https as $(hostname).cast.xoxo.sh (the cast
# receiver only trusts public CAs). needs a dns A record for that name pointing
# at the fixed wifi ip (managed in terraform, not by certbot). certbot only
# creates/removes the temporary _acme-challenge TXT record via the cloudflare
# plugin (certbot-dns-cloudflare, see certbot below).
#
# 1. cloudflare credentials for certbot. the token needs Zone:DNS:Edit on
#    xoxo.sh only; use a token made for acme/dns challenges, NOT the terraform
#    one. ~/.config/cloudflare/ holds one file per token (raw token only)
CF_TOKEN=~/.config/cloudflare/xoxo-sh-token
sudo install -m 0600 /dev/null /etc/letsencrypt/cloudflare-xoxo-sh.ini
sudo sh -c 'printf "dns_cloudflare_api_token = %s\n" "$(cat "$1")" > /etc/letsencrypt/cloudflare-xoxo-sh.ini' _ "$CF_TOKEN"
# 2. deploy hook (root-owned copy): copies the cert to ~/.config/cast/tls, 0600
sudo install -m 0755 -o root -g root \
  ~/src/shell-config/cast/cast-cert-hook.sh \
  /etc/letsencrypt/renewal-hooks/deploy/cast-cert.sh
# 3. issue; the hook runs after issuance and after every renewal
#    (certbot-renew.timer renews unattended)
sudo certbot certonly \
  --dns-cloudflare \
  --dns-cloudflare-credentials /etc/letsencrypt/cloudflare-xoxo-sh.ini \
  --dns-cloudflare-propagation-seconds 30 \
  -d "$(hostname).cast.xoxo.sh"
# if ~/.config/cast/tls is empty afterwards, run the hook by hand:
sudo RENEWED_LINEAGE=/etc/letsencrypt/live/$(hostname).cast.xoxo.sh \
  /etc/letsencrypt/renewal-hooks/deploy/cast-cert.sh
# a stale negative dns answer (looked up before the record existed) can be
# cleared with:
sudo resolvectl flush-caches

# vulkan
yay -S \
  vulkan-tools \
  libva-utils \
  vdpauinfo

# misc cloud stuff
yay -S \
  google-cloud-cli-lite \
  google-cloud-cli-gke-gcloud-auth-plugin \
  terraform \
  kubectl \
  helm \
  sops \
  age

# basic docker compose
yay -S \
  docker \
  docker-compose
sudo systemctl enable --now \
  docker.service \
  containerd.service
sudo usermod -aG docker $USER
newgrp docker

# basic podman
yay -S \
  podman \
  podman-compose \
  runc

# basic certbot + cloudflare
yay -S \
  certbot \
  certbot-dns-cloudflare
sudo systemctl enable --now certbot-renew.timer

# remove old nginx
yay -Rs \
  nginx-mainline \
  nginx-mainline-mod-brotli \
  nginx-mainline-mod-headers-more \
  nginx-mainline-src

# basic nginx + brotli + headers more + modsec + core rule set (crs)
yay -S \
  nginx \
  nginx-mod-brotli \
  nginx-mod-headers-more \
  nginx-mod-modsecurity \
  modsecurity-crs

$ cat /etc/nginx/nginx.conf
worker_processes  4;

include modules.d/*.conf;

events {
    worker_connections  1024;
}

http {
    modsecurity on;
    modsecurity_rules_file /etc/modsecurity/modsecurity.conf;
    modsecurity_transaction_id '$request_id';

    include       mime.types;
    default_type  application/octet-stream;

    log_format  main  '$remote_addr - $remote_user [$time_local] "$request" '
                      '$status $body_bytes_sent "$http_referer" '
                      '"$http_user_agent" "$http_x_forwarded_for"';

    access_log  syslog:server=unix:/dev/log main;

    sendfile        on;
    keepalive_timeout  65;
    types_hash_max_size 4096;

    include /etc/nginx/sites-enabled/*;
}

# fix directories
sudo mkdir /etc/nginx/sites-available /etc/nginx/sites-enabled
sudo systemctl restart nginx

# test:
curl -v 'https://example.com/?test=<script>alert("xss")</script>'

# rebuild a package
yay -S --answerclean All --rebuildall <PACKAGE>

# install java and set as default
yay -S jdk-openjdk
sudo archlinux-java set $(basename "$(ls -d /usr/lib/jvm/java-*|head -1)")
```

- [Issues with wkd/ntp behind http_proxy][wkd-ntp-proxy-issues]
- [GCP/GCE notes][gcp-gce-notes]

[wkd-ntp-proxy-issues]: https://github.com/archlinux/archinstall/issues/1852
[gcp-gce-notes]: https://gist.github.com/mukaschultze/1167a104ca245a57508e4df66d6c686a
