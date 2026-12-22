# The runner builds runtime.tar from the guest's Fedora Python RPMs, offline.
FROM scratch
ADD runtime.tar /
ENV PATH=/usr/bin HOME=/tmp LANG=C.UTF-8 TZ=UTC
USER 1000:1000
ENTRYPOINT ["/usr/bin/python3", "-IB", "/opt/rld/rld.py"]
