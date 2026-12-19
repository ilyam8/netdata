PLUGIN_NAME=		netdata-repo
PLUGIN_VERSION=		0.7.12
PLUGIN_LICENSE=		GPLv3+
PLUGIN_COMMENT=		Netdata Agent management and signed repository (lab only)
PLUGIN_WWW=		https://www.netdata.cloud/
PLUGIN_TIER=		4

.include "../../Mk/plugins.mk"

# Only the public key belongs in this disposable build tree.
.if !exists(${.CURDIR}/lab.pub)
.error Supply the lab catalog public key as lab.pub before building
.endif
LAB_FINGERPRINT!=	sha256 -q "${.CURDIR}/lab.pub"
.if empty(LAB_FINGERPRINT)
.error Could not fingerprint lab.pub
.endif
SED_REPLACE+=		-e "s=%%LAB_FINGERPRINT%%=${LAB_FINGERPRINT}=g"
