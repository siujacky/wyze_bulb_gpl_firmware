################################################################################
#
# thingino-fusslink
#
################################################################################

THINGINO_FUSSLINK_SITE_METHOD = local
THINGINO_FUSSLINK_SITE = $(THINGINO_FUSSLINK_PKGDIR)/files
THINGINO_FUSSLINK_LICENSE = MIT
THINGINO_FUSSLINK_DEPENDENCIES = thingino-core mbedtls

ifeq ($(BR2_PACKAGE_THINGINO_WEBUI),y)
# Install WebUI assets after thingino-webui so assemble_plugins.py discovers fusslink.webui.json
THINGINO_FUSSLINK_DEPENDENCIES += thingino-webui
endif

define THINGINO_FUSSLINK_BUILD_CMDS
	$(TARGET_CC) $(TARGET_CFLAGS) -Os -Wall -Wextra -Werror \
		-ffunction-sections -fdata-sections \
		-I$(@D) \
		-o $(@D)/thingino-fusslink \
		$(@D)/thingino_fusslink.c $(@D)/cctv_crypto.c $(@D)/cctv_udcp.c \
		$(TARGET_LDFLAGS) -Wl,--gc-sections \
		-lmbedtls -lmbedx509 -lmbedcrypto -lm
endef

define THINGINO_FUSSLINK_INSTALL_WWW_CMDS
	$(INSTALL) -D -m 0644 $(@D)/fusslink.webui.json \
		$(TARGET_DIR)/var/www/a/plugins/fusslink.webui.json
	$(INSTALL) -D -m 0644 $(@D)/www/config-fusslink.html \
		$(TARGET_DIR)/var/www/config-fusslink.html
	$(INSTALL) -D -m 0644 $(@D)/www/a/config-fusslink.js \
		$(TARGET_DIR)/var/www/a/config-fusslink.js
	$(INSTALL) -D -m 0755 $(@D)/www/x/json-config-fusslink.cgi \
		$(TARGET_DIR)/var/www/x/json-config-fusslink.cgi
endef

define THINGINO_FUSSLINK_INSTALL_TARGET_CMDS
	$(INSTALL) -D -m 0755 $(@D)/thingino-fusslink \
		$(TARGET_DIR)/usr/bin/thingino-fusslink
	$(INSTALL) -D -m 0755 $(@D)/S99fusslink \
		$(TARGET_DIR)/etc/init.d/S99fusslink
	$(INSTALL) -D -m 0644 $(@D)/thingino-fusslink.json \
		$(TARGET_DIR)/usr/share/thingino-defaults/45-fusslink.json
	$(if $(BR2_PACKAGE_THINGINO_WEBUI),$(THINGINO_FUSSLINK_INSTALL_WWW_CMDS))
endef

$(eval $(generic-package))
