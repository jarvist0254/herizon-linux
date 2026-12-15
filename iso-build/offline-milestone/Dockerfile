# The locally cached v1 image contains the already installed Debian build toolchain.
# Its immutable image ID is captured with every build's external input receipt.
ARG BASE_IMAGE=herizon-iso-builder:v1
FROM ${BASE_IMAGE}
WORKDIR /build
COPY build_iso.sh boot_acceptance.py /build/
COPY isolinux.cfg grub.cfg grub-early.cfg /build/
RUN chmod 0755 /build/build_iso.sh
CMD ["/build/build_iso.sh"]
