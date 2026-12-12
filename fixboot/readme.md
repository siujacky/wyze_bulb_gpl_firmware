
this fix boot patch the uboot

after flash it using https://webflash.thingino.com/

at the uboot run 

setenv mtdparts 'sfc0_nor:320k(boot),64k(env),64k(backup),1600k(kernel),6784k(rootfs),7552k(data),16384k@0(all)'


setenv data_addr 0x8a0000


setenv data_size 0x760000


saveenv
