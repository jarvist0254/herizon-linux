FROM debian:trixie-slim

ENV DEBIAN_FRONTEND=noninteractive

# Install Debian 13 Trixie kernel, live-boot tools, system init, python, and ISO tools
RUN apt-get update && apt-get install -y --no-install-recommends \
    linux-image-amd64 \
    live-boot \
    live-boot-initramfs-tools \
    initramfs-tools \
    systemd-sysv \
    udev \
    dbus \
    python3 \
    python3-minimal \
    sudo \
    bash \
    coreutils \
    util-linux \
    procps \
    iproute2 \
    net-tools \
    pciutils \
    usbutils \
    ca-certificates \
    curl \
    less \
    nano \
    isolinux \
    syslinux-common \
    xorriso \
    squashfs-tools \
    grub-pc-bin \
    grub-efi-amd64-bin \
    mtools \
    dosfstools \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build

COPY build_iso.sh /build/build_iso.sh
COPY isolinux.cfg /build/isolinux.cfg
COPY grub.cfg /build/grub.cfg
COPY grub-early.cfg /build/grub-early.cfg

RUN chmod +x /build/build_iso.sh

CMD ["/build/build_iso.sh"]
