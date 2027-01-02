# Herizon Linux by JE Horizon

This archive covers the Herizon assistant, its desktop integration and relevant package scripts for Debian release 1.2.4.1~rc.4-1. The matching ISO has SHA-256 `aa38e392bd07b30e7f56365ce215a6d00a14086a27872ec0b19a2bc66e0efb32`.

## Contents

- The src directory mirrors installed paths for the assistant, launchers, desktop entries and service units. Files under integration capture additional installed helpers and the manual.
- The packaging directory records Debian control files and maintainer scripts. They are supplied for inspection and run under dpkg during installation.
- SHA256SUMS covers the files in this archive. Verify the outer archive against the signed release checksums before using any of these files.

The RC4 package recipe, snapshot proofs, application inventory and rebuild notes are included. See REBUILD.md for the required inputs and tested scope.

## Scope

This is a Herizon source snapshot. It excludes Debian package sources, unrelated applications, the full binary image, private keys, trained weights, model training data and training infrastructure. The system image retains upstream copyright and license notices. Refer to /usr/share/doc on the installed system, /opt/herizon/controller and /opt/herizon/models. Debian source versions can be looked up at https://sources.debian.org/ and https://snapshot.debian.org/. No permission to redistribute third-party components beyond their own license terms is implied.

Questions about corresponding source or missing materials can be sent to support@jehorizon.com.
