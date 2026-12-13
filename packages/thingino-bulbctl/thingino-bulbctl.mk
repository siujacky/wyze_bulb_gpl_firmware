################################################################################
#
# thingino-bulbctl
#
################################################################################

THINGINO_BULBCTL_VERSION = 1.0.0
THINGINO_BULBCTL_SITE_METHOD = local
THINGINO_BULBCTL_SITE = $(THINGINO_BULBCTL_PKGDIR)/files
THINGINO_BULBCTL_LICENSE = MIT

define THINGINO_BULBCTL_LINUX_CONFIG_FIXUPS
	# Configure T41NQ DWC2 USB controller as peripheral-only composite gadget
	# (ConfigFS CDC-ACM serial console /dev/ttyGS0 + Removable USB Mass Storage)
	# while dropping host HCD to keep uImage comfortably under 1600 KiB.
	$(call KCONFIG_DISABLE_OPT,CONFIG_HID_GENERIC)
	$(call KCONFIG_DISABLE_OPT,CONFIG_USB_HID)
	$(call KCONFIG_DISABLE_OPT,CONFIG_USB_NET_DRIVERS)
	$(call KCONFIG_DISABLE_OPT,CONFIG_USB)
	$(call KCONFIG_DISABLE_OPT,CONFIG_USB_DWC2_HOST)
	$(call KCONFIG_DISABLE_OPT,CONFIG_USB_DWC2_DUAL_ROLE)
	$(call KCONFIG_ENABLE_OPT,CONFIG_CONFIGFS_FS)
	$(call KCONFIG_ENABLE_OPT,CONFIG_BLK_DEV)
	$(call KCONFIG_ENABLE_OPT,CONFIG_BLK_DEV_LOOP)
	$(call KCONFIG_SET_OPT,CONFIG_BLK_DEV_LOOP_MIN_COUNT,2)
	$(call KCONFIG_ENABLE_OPT,CONFIG_USB_SUPPORT)
	$(call KCONFIG_ENABLE_OPT,CONFIG_USB_COMMON)
	$(call KCONFIG_ENABLE_OPT,CONFIG_USB_PHY)
	$(call KCONFIG_ENABLE_OPT,CONFIG_INGENIC_INNOPHY)
	$(call KCONFIG_ENABLE_OPT,CONFIG_USB_GADGET)
	$(call KCONFIG_SET_OPT,CONFIG_USB_GADGET_VBUS_DRAW,2)
	$(call KCONFIG_SET_OPT,CONFIG_USB_GADGET_STORAGE_NUM_BUFFERS,2)
	$(call KCONFIG_ENABLE_OPT,CONFIG_USB_DWC2)
	$(call KCONFIG_ENABLE_OPT,CONFIG_USB_DWC2_PERIPHERAL)
	$(call KCONFIG_ENABLE_OPT,CONFIG_USB_DWC2_DMA_BUFFER_MODE)
	$(call KCONFIG_SET_OPT,CONFIG_USB_CONFIGFS,m)
	$(call KCONFIG_ENABLE_OPT,CONFIG_USB_CONFIGFS_ACM)
	$(call KCONFIG_ENABLE_OPT,CONFIG_USB_CONFIGFS_MASS_STORAGE)
	$(call KCONFIG_DISABLE_OPT,CONFIG_USB_G_SERIAL)
	# Enable Ingenic T41 hardware PWM7 on PB16 (GPIO 48, FUNC2) for E26 white bulb dimming
	$(call KCONFIG_ENABLE_OPT,CONFIG_PWM)
	$(call KCONFIG_ENABLE_OPT,CONFIG_PWM_SYSFS)
	$(call KCONFIG_ENABLE_OPT,CONFIG_PWM_INGENIC)
	$(call KCONFIG_DISABLE_OPT,CONFIG_PWM_INGENIC_V2)
	$(call KCONFIG_ENABLE_OPT,CONFIG_PWM_CHANNEL7_ENABLE)
	$(call KCONFIG_ENABLE_OPT,CONFIG_PWM_CHANNEL7_PB16)
	$(call KCONFIG_DISABLE_OPT,CONFIG_PWM_CHANNEL7_PD12)
endef

define THINGINO_BULBCTL_BUILD_CMDS
	$(TARGET_CC) $(TARGET_CFLAGS) -Os -std=c99 -Wall -Wextra -Werror \
		-ffunction-sections -fdata-sections \
		-o $(@D)/wyze-bulb-ctl \
		$(@D)/wyze-bulb-ctl.c \
		$(TARGET_LDFLAGS) -Wl,--gc-sections
endef

define THINGINO_BULBCTL_INSTALL_TARGET_CMDS
	$(INSTALL) -D -m 0755 $(@D)/wyze-bulb-ctl \
		$(TARGET_DIR)/usr/sbin/wyze-bulb-ctl
	$(INSTALL) -D -m 0755 $(@D)/console-auth \
		$(TARGET_DIR)/usr/sbin/console-auth
	$(INSTALL) -D -m 0755 $(@D)/console-getty \
		$(TARGET_DIR)/usr/sbin/console-getty
	$(INSTALL) -D -m 0755 $(@D)/usb-console-getty \
		$(TARGET_DIR)/usr/sbin/usb-console-getty
	$(INSTALL) -D -m 0755 $(@D)/usb-sdcard \
		$(TARGET_DIR)/usr/sbin/usb-sdcard
	$(INSTALL) -D -m 0755 $(@D)/usb-recv \
		$(TARGET_DIR)/usr/sbin/usb-recv
	$(INSTALL) -D -m 0755 $(@D)/wyze-app-flash \
		$(TARGET_DIR)/usr/sbin/wyze-app-flash
	$(INSTALL) -D -m 0755 $(@D)/wyze-wifi-apply \
		$(TARGET_DIR)/usr/sbin/wyze-wifi-apply
	$(INSTALL) -D -m 0755 $(@D)/ssh-ctl \
		$(TARGET_DIR)/usr/sbin/ssh-ctl
	$(INSTALL) -D -m 0755 $(@D)/wyze-gpio-probe \
		$(TARGET_DIR)/usr/sbin/wyze-gpio-probe
	$(INSTALL) -D -m 0644 $(@D)/thingino-button.conf \
		$(TARGET_DIR)/etc/thingino-button.conf
	$(INSTALL) -D -m 0755 $(@D)/S06usb-gadget \
		$(TARGET_DIR)/etc/init.d/S06usb-gadget
	$(INSTALL) -D -m 0755 $(@D)/S08wyze-hw-io \
		$(TARGET_DIR)/etc/init.d/S08wyze-hw-io
	$(INSTALL) -D -m 0755 $(@D)/S95bulbctl \
		$(TARGET_DIR)/etc/init.d/S95bulbctl
endef

$(eval $(generic-package))
