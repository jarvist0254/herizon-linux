FROM herizon-desktop-builder:20261004-r2
COPY build_iso.sh boot_acceptance.py grub.cfg grub-early.cfg isolinux.cfg herizon-wallpaper-official.png herizon-logo.svg /build/
RUN chmod 0755 /build/build_iso.sh
ENTRYPOINT ["/build/build_iso.sh"]
