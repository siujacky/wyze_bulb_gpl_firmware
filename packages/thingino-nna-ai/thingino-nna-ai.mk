################################################################################
#
# thingino-nna-ai
#
################################################################################

THINGINO_NNA_AI_VERSION = 1.0.0
THINGINO_NNA_AI_SITE_METHOD = local
THINGINO_NNA_AI_SITE = $(THINGINO_NNA_AI_PKGDIR)
THINGINO_NNA_AI_LICENSE = GPL-3.0-or-later, MIT

define THINGINO_NNA_AI_BUILD_CMDS
	$(MAKE) -C $(@D)/src clean all \
		CC="$(TARGET_CC)" \
		CFLAGS="$(TARGET_CFLAGS) -O3 -funroll-loops -fno-strict-aliasing" \
		LDFLAGS="$(TARGET_LDFLAGS) -lpthread -lm"
endef

define THINGINO_NNA_AI_INSTALL_TARGET_CMDS
	$(INSTALL) -D -m 0755 $(@D)/src/mars-detect \
		$(TARGET_DIR)/usr/bin/mars-detect
	$(INSTALL) -D -m 0755 $(@D)/files/wyze-ai-ctl \
		$(TARGET_DIR)/usr/sbin/wyze-ai-ctl
	$(INSTALL) -D -m 0755 $(@D)/files/S96wyze-ai \
		$(TARGET_DIR)/etc/init.d/S96wyze-ai
	mkdir -p $(TARGET_DIR)/etc/models
endef

$(eval $(generic-package))
