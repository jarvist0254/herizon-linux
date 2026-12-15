FROM herizon-desktop-builder:20261004-r2
RUN apt-get update --error-on=any && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends calamares calamares-settings-debian console-setup grub2-common e2fsprogs apt-utils gpgv librsvg2-common locales mate-polkit qt6-gtk-platformtheme qml6-module-qtquick-window qt6-svg-plugins util-linux-extra && DEBIAN_FRONTEND=noninteractive apt-get -o Dpkg::Options::=--force-confold upgrade -y
COPY build_iso.sh boot_acceptance.py grub.cfg grub-early.cfg isolinux.cfg herizon-wallpaper-official.png herizon-logo.svg herizon-archive-keyring.asc prepare_app_packs.sh /build/
ENV HERIZON_IMAGE_BUILD=1
RUN sed -i 's/\r$//' /build/*.sh /build/*.py /build/*.cfg /build/*.asc && chmod 0755 /build/build_iso.sh
ENTRYPOINT ["/build/build_iso.sh"]
