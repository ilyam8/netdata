PORTNAME=	netdata
BASE_VERSION=	2.13.0
NIGHTLY_BUILD=	609
DISTVERSION=	${BASE_VERSION}.${NIGHTLY_BUILD}
DISTNAME=	${PORTNAME}-v${BASE_VERSION}-${NIGHTLY_BUILD}-nightly
WRKSRC=		${WRKDIR}/${PORTNAME}-v${BASE_VERSION}-${NIGHTLY_BUILD}-gfaddeb1573
CATEGORIES=	net-mgmt
MASTER_SITES=	https://github.com/netdata/netdata-nightlies/releases/download/v${BASE_VERSION}-${NIGHTLY_BUILD}-nightly/:nightly \
		https://dl.nkeor.me/freebsd/netdata/:dashboard \
		https://www.sqlite.org/${SQLITE_VERSION_YEAR}/:sqlite
DISTFILES=	${DISTNAME}${EXTRACT_SUFX}:nightly \
		sqlite-src-${SQLITE_VERSION_NUMBER}.zip:sqlite
DIST_SUBDIR=	${PORTNAME}

MAINTAINER= local-build@example.invalid
COMMENT=	Scalable distributed realtime performance and health monitoring
WWW=		https://github.com/netdata/netdata

LICENSE=	GPLv3
LICENSE_FILE_GPLv3=	${WRKSRC}/LICENSE

LIB_DEPENDS=	libabsl_base.so:devel/abseil \
		libbrotlicommon.so:archivers/brotli \
		libcurl.so:ftp/curl \
		libjson-c.so:devel/json-c \
		liblz4.so:archivers/liblz4 \
		libpcre2-8.so:devel/pcre2 \
		libprotobuf.so:devel/protobuf \
		libuuid.so:misc/libuuid \
		libuv.so:devel/libuv \
		libyaml.so:textproc/libyaml \
		libzstd.so:archivers/zstd
RUN_DEPENDS=    bash:shells/bash

USES=		cmake compiler:c++17-lang cpe localbase:ldflags pathfix \
		pkgconfig:both shebangfix ssl


USE_RC_SUBR=	${PORTNAME}
SHEBANG_GLOB=	*

# The Go plugins are built by CMake, not by the ports Go target
CONFIGURE_ENV+=	${GO_ENV}
CONFIGURE_ENV+= GOROOT=${LOCALBASE}/go${GO_SUFFIX} GOTOOLCHAIN=local
MAKE_ENV+=	${GO_ENV}
MAKE_ENV+= GOROOT=${LOCALBASE}/go${GO_SUFFIX} GOTOOLCHAIN=local GOPROXY=off GOMAXPROCS=${MAKE_JOBS_NUMBER}

CMAKE_ON=	DISABLE_HARDENING
CMAKE_ARGS+= -DWEB_DIR=share/netdata/web -DUSE_LTO=OFF
CMAKE_ARGS+=	-DNETDATA_SQLITE_SOURCE_DIR=${WRKDIR}/sqlite-src-${SQLITE_VERSION_NUMBER}

CMAKE_OFF=	ENABLE_PLUGIN_PYTHON ENABLE_NETDATA_JOURNAL_FILE_READER ENABLE_PLUGIN_CGROUP_NETWORK \
		ENABLE_PLUGIN_DEBUGFS ENABLE_PLUGIN_EBPF ENABLE_PLUGIN_IBM \
		ENABLE_PLUGIN_LOCAL_LISTENERS ENABLE_PLUGIN_NETFLOW \
		ENABLE_PLUGIN_NETWORK_VIEWER ENABLE_PLUGIN_NFACCT \
		ENABLE_PLUGIN_OTEL ENABLE_PLUGIN_PERF ENABLE_PLUGIN_SLABINFO \
		ENABLE_PLUGIN_SYSTEMD_JOURNAL ENABLE_PLUGIN_XENSTAT

CFLAGS+=	-D_WANT_VMMETER

EXTRACT_AFTER_ARGS= --no-same-owner --no-same-permissions

SUB_FILES=	${PORTNAME}.conf.sample
SUB_LIST=	NETDATA_CACHE=${NETDATA_CACHE} \
		NETDATA_LOG=${NETDATA_LOG} \
		NETDATA_PERST=${NETDATA_PERST} \
		NETDATA_RUN=${NETDATA_RUN}

USERS=		netdata
GROUPS=		netdata

NETDATA_CACHE=	/var/cache/${PORTNAME}
NETDATA_LOG=	/var/log/${PORTNAME}
NETDATA_PERST=	/var/db/${PORTNAME}
NETDATA_RUN=	/var/run/${PORTNAME}

# Keep in sync with packaging/cmake/Modules/NetdataSQLite.cmake
SQLITE_VERSION_NUMBER=	3530400
SQLITE_VERSION_YEAR=	2026

# Upstream only publishes a rolling, unversioned agent.tar.gz
NETDATA_DASHBOARD_VERSION=	20260115

PLIST_SUB=	NETDATA_CACHE=${NETDATA_CACHE} \
		NETDATA_LOG=${NETDATA_LOG} \
		NETDATA_PERST=${NETDATA_PERST} \
		NETDATA_RUN=${NETDATA_RUN}

OPTIONS_DEFINE=		CUPS DASHBOARD FREEIPMI GOPLUGIN ML PROMETHEUS
OPTIONS_DEFAULT=	DASHBOARD GOPLUGIN ML
OPTIONS_SUB=		yes

CUPS_DESC=		Enable support for cups
DASHBOARD_DESC=		Enable agent dashboard
FREEIPMI_DESC=		Enable support for freeipmi
GOPLUGIN_DESC=		Enable the Go based collector plugins
ML_DESC=		Enable anomaly detection
PROMETHEUS_DESC=	Enable prometheus remote write exporter

CUPS_LIB_DEPENDS=	libcups.so:print/cups
CUPS_CMAKE_BOOL=	ENABLE_PLUGIN_CUPS

DASHBOARD_DISTFILES=	agent_${NETDATA_DASHBOARD_VERSION}.tar.gz:dashboard
DASHBOARD_CMAKE_BOOL=	ENABLE_DASHBOARD

FREEIPMI_LIB_DEPENDS=	libfreeipmi.so:sysutils/freeipmi
FREEIPMI_CMAKE_BOOL=	ENABLE_PLUGIN_FREEIPMI

GOPLUGIN_USES=		go:1.27+,no_targets,modules
GOPLUGIN_DISTFILES= netdata-go-vendor-${DISTVERSION}.tar.gz:localvendor
GOPLUGIN_CMAKE_BOOL=	ENABLE_PLUGIN_GO ENABLE_PLUGIN_SCRIPTS

ML_CMAKE_BOOL=		ENABLE_ML

PROMETHEUS_LIB_DEPENDS=	libabsl_base.so:devel/abseil \
			libprotobuf.so:devel/protobuf \
			libsnappy.so:archivers/snappy
PROMETHEUS_CMAKE_BOOL=	ENABLE_EXPORTER_PROMETHEUS_REMOTE_WRITE

.include <bsd.port.options.mk>

.if ${PORT_OPTIONS:MDASHBOARD}
LICENSE+=			NCUL1
LICENSE_COMB=			multi
LICENSE_NAME_NCUL1=		Netdata Cloud UI License v1.0
LICENSE_FILE_NCUL1=		${WRKDIR}/dist/agent/v3/LICENSE.md
LICENSE_PERMS_NCUL1=		dist-mirror pkg-mirror auto-accept
LICENSE_DISTFILES_NCUL1=	agent_${NETDATA_DASHBOARD_VERSION}.tar.gz

CMAKE_ARGS+=	-DDASHBOARD_URL=file://${DISTDIR}/${DIST_SUBDIR}/agent_${NETDATA_DASHBOARD_VERSION}.tar.gz
.endif

post-install:
	${ECHO_CMD} "INSTALL_TYPE='binpkg-freebsd'" > ${STAGEDIR}${ETCDIR}/.install-type
	${MKDIR} ${STAGEDIR}${ETCDIR} \
		 ${STAGEDIR}${PREFIX}/etc/newsyslog.conf.d \
		 ${STAGEDIR}${NETDATA_CACHE} \
		 ${STAGEDIR}${NETDATA_LOG} \
		 ${STAGEDIR}${NETDATA_PERST} \
		 ${STAGEDIR}${NETDATA_PERST}/cloud.d \
		 ${STAGEDIR}${NETDATA_PERST}/registry \
		 ${STAGEDIR}${NETDATA_RUN}
	${INSTALL_DATA} ${WRKDIR}/netdata.conf.sample ${STAGEDIR}${ETCDIR}/netdata.conf.sample
	${INSTALL_DATA} ${FILESDIR}/netdata.newsyslog.conf.sample ${STAGEDIR}${ETCDIR}/netdata.newsyslog.conf.sample
	${INSTALL_SCRIPT} ${FILESDIR}/netdata_required.sample ${STAGEDIR}${PREFIX}/etc/rc.d
	${TOUCH} ${STAGEDIR}${ETCDIR}/.opt-out-from-anonymous-statistics
	${RM} -r ${STAGEDIR}${PREFIX}/libexec/${PORTNAME}/netdata-updater.sh \
		 ${STAGEDIR}${PREFIX}/lib/${PORTNAME}/conf.d/netdata-updater.conf \
		 ${STAGEDIR}${PREFIX}/lib/${PORTNAME}/system \
		 ${STAGEDIR}${PREFIX}/var
	${FIND} ${STAGEDIR}${PREFIX}/lib/${PORTNAME} -type f -name "*.conf" -exec ${MV} {} {}.sample \;

post-install-GOPLUGIN-on:
	${MKDIR} ${STAGEDIR}${ETCDIR}/scripts.d

# Dashboard file names carry content hashes, so list them dynamically
post-install-DASHBOARD-on:
	@${FIND} ${STAGEDIR}${DATADIR}/web -type f -a ! -name 'netdata-swagger.*' | \
		${SED} -e 's|^${STAGEDIR}${PREFIX}/||' | ${SORT} >> ${TMPPLIST}

.include <bsd.port.mk>
