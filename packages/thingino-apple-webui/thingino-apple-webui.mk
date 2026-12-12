################################################################################
#
# thingino-apple-webui
#
################################################################################

THINGINO_APPLE_WEBUI_VERSION = 1.0.0
THINGINO_APPLE_WEBUI_SITE_METHOD = local
THINGINO_APPLE_WEBUI_SITE = $(THINGINO_APPLE_WEBUI_PKGDIR)/files
THINGINO_APPLE_WEBUI_LICENSE = MIT
THINGINO_APPLE_WEBUI_DEPENDENCIES = thingino-core thingino-jct thingino-webserver

ifeq ($(BR2_PACKAGE_THINGINO_WEBUI),y)
THINGINO_APPLE_WEBUI_DEPENDENCIES += thingino-webui
endif

ifeq ($(BR2_PACKAGE_THINGINO_FUSSLINK),y)
THINGINO_APPLE_WEBUI_DEPENDENCIES += thingino-fusslink
endif

define THINGINO_APPLE_WEBUI_INSTALL_TARGET_CMDS
	$(INSTALL) -D -m 0755 $(@D)/cctv-factory-reset \
		$(TARGET_DIR)/usr/sbin/cctv-factory-reset
	$(INSTALL) -D -m 0755 $(@D)/www/x/api.cgi \
		$(TARGET_DIR)/var/www/x/api.cgi
	$(INSTALL) -D -m 0755 $(@D)/www/x/legacy-url-recovery.cgi \
		$(TARGET_DIR)/var/www/x/legacy-url-recovery.cgi
	$(INSTALL) -D -m 0644 $(@D)/www/index.html \
		$(TARGET_DIR)/var/www/index.html
	$(INSTALL) -D -m 0644 $(@D)/www/setup.html \
		$(TARGET_DIR)/var/www/setup.html
	$(INSTALL) -D -m 0644 $(@D)/www/docs.html \
		$(TARGET_DIR)/var/www/docs.html
	$(INSTALL) -D -m 0644 $(@D)/www/openapi.json \
		$(TARGET_DIR)/var/www/openapi.json
	$(INSTALL) -D -m 0644 $(@D)/www/setup.html \
		$(TARGET_DIR)/var/www-portal/index.html
	$(INSTALL) -D -m 0755 $(@D)/www-portal/x/portal.cgi \
		$(TARGET_DIR)/var/www-portal/x/portal.cgi
endef

# Run late in ROOTFS_PRE_CMD_HOOKS so Apple HIG cleanly replaces Bootstrap HTML/CDN
# assets while preserving /var/www/x/* CGI helpers and /var/www/onvif/*.
define THINGINO_APPLE_WEBUI_REPLACE_FINAL
	rm -f $(TARGET_DIR)/var/www/index.cgi \
		$(TARGET_DIR)/var/www/preview.html \
		$(TARGET_DIR)/var/www/preview-fmp4.html \
		$(TARGET_DIR)/var/www/preview-mjpeg.html \
		$(TARGET_DIR)/var/www/login.html \
		$(TARGET_DIR)/var/www/config-*.html \
		$(TARGET_DIR)/var/www/info*.html \
		$(TARGET_DIR)/var/www/tool-*.html \
		$(TARGET_DIR)/var/www/reset.html \
		$(TARGET_DIR)/var/www/firmware-reset.html \
		$(TARGET_DIR)/var/www/wait.html \
		$(TARGET_DIR)/var/www/gphotos-auth-callback.html
	rm -rf $(TARGET_DIR)/var/www/a/vendor $(TARGET_DIR)/var/www/a/vendor-lite
	$(INSTALL) -D -m 0644 $(THINGINO_APPLE_WEBUI_PKGDIR)/files/www/index.html \
		$(TARGET_DIR)/var/www/index.html
	$(INSTALL) -D -m 0644 $(THINGINO_APPLE_WEBUI_PKGDIR)/files/www/setup.html \
		$(TARGET_DIR)/var/www/setup.html
	$(INSTALL) -D -m 0644 $(THINGINO_APPLE_WEBUI_PKGDIR)/files/www/docs.html \
		$(TARGET_DIR)/var/www/docs.html
	$(INSTALL) -D -m 0644 $(THINGINO_APPLE_WEBUI_PKGDIR)/files/www/openapi.json \
		$(TARGET_DIR)/var/www/openapi.json
	$(INSTALL) -D -m 0644 $(THINGINO_APPLE_WEBUI_PKGDIR)/files/www/setup.html \
		$(TARGET_DIR)/var/www-portal/index.html
	$(INSTALL) -D -m 0755 $(THINGINO_APPLE_WEBUI_PKGDIR)/files/www-portal/x/portal.cgi \
		$(TARGET_DIR)/var/www-portal/x/portal.cgi
	$(INSTALL) -D -m 0755 $(THINGINO_APPLE_WEBUI_PKGDIR)/files/www/x/api.cgi \
		$(TARGET_DIR)/var/www/x/api.cgi
	$(INSTALL) -D -m 0755 $(THINGINO_APPLE_WEBUI_PKGDIR)/files/www/x/legacy-url-recovery.cgi \
		$(TARGET_DIR)/var/www/x/legacy-url-recovery.cgi
endef
ROOTFS_PRE_CMD_HOOKS += THINGINO_APPLE_WEBUI_REPLACE_FINAL

$(eval $(generic-package))
