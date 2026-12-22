# Stand-in directory for testing: a Samba Active Directory domain controller
# built only from the official Ubuntu base and Ubuntu's own packages.
# For demonstrations and tests. Never use this in place of a real directory.
FROM ubuntu:noble-20261120.1

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      samba samba-ad-dc samba-ad-provision winbind ldb-tools tini \
 && rm -rf /var/lib/apt/lists/* \
 && rm -f /etc/samba/smb.conf

COPY entrypoint.sh /usr/local/sbin/mock-ad-entrypoint
COPY seed.tsv /etc/mock-ad/seed.tsv
RUN chmod 0755 /usr/local/sbin/mock-ad-entrypoint

# /var/lib/samba holds the directory database and the generated smb.conf.
VOLUME ["/var/lib/samba"]
EXPOSE 389 636
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/sbin/mock-ad-entrypoint"]
