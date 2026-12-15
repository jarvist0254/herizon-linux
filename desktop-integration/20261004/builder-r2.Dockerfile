# Builder r2: r1 plus the Herizon desktop look (dark GTK + icon theme).
# Small leaf packages only; all 30 core packages and 9 offline pack caches
# come from the r1 base unchanged.
FROM herizon-desktop-builder:20261004-r1
RUN set -eu; \
    apt-get update; \
    apt-get install --yes --no-install-recommends greybird-gtk-theme papirus-icon-theme; \
    apt-get clean; \
    dpkg-query -W -f='${Package}\t${Version}\t${Architecture}\n' greybird-gtk-theme papirus-icon-theme; \
    test -d /usr/share/themes/Greybird-dark; \
    test -d /usr/share/icons/Papirus-Dark
