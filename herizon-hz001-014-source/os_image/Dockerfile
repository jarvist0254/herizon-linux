ARG BASE_IMAGE=herizon-offline-builder:20261003-r4
FROM ${BASE_IMAGE}
WORKDIR /build
# Keep the Debian system Python unchanged. Package wheel hashes bind this build.
RUN curl -fsSLo /tmp/pip.pyz https://bootstrap.pypa.io/pip/pip.pyz \
 && mkdir -p /wheels /opt/herizon/python \
 && python3 /tmp/pip.pyz download --only-binary=:all: --dest /wheels torch==2.9.1+cpu --index-url https://download.pytorch.org/whl/cpu \
 && python3 /tmp/pip.pyz download --only-binary=:all: --dest /wheels transformers==4.46.3 safetensors==0.4.5 \
 && sha256sum /wheels/*.whl > /opt/herizon/python-wheels.sha256 \
 && python3 /tmp/pip.pyz install --no-index --find-links=/wheels --target /opt/herizon/python torch==2.9.1+cpu transformers==4.46.3 safetensors==0.4.5 \
 && python3 /tmp/pip.pyz list --path /opt/herizon/python --format=json > /opt/herizon/python-packages.json
ENV PYTHONPATH=/opt/herizon:/opt/herizon/python HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false
COPY build_iso.sh boot_acceptance.py /build/
COPY isolinux.cfg grub.cfg grub-early.cfg /build/
RUN chmod 0755 /build/build_iso.sh
CMD ["/build/build_iso.sh"]
