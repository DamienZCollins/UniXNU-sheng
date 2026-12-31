// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "power.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static unsigned int checks;
#define CHECK(e) do { ++checks; if (!(e)) { fprintf(stderr,"FAIL line %d: %s\n",__LINE__,#e); exit(1); } } while (0)
#define CPU(m,t) "version=1 available=1 sequence=66 sample_ns=1200054112 age_ns=1000000 interval_ns=50000 mode=4 busy_valid=1 touch_boost=1 frame_floor=0 boost_enabled=1 power_mode=" m " panel_off=0 thermal_level=" t " gold_shed=0 rec_mask=0xff\n" \
                 "d0 cpus=0-2 busy_pm=233\n" "d1 cpus=3-6 busy_pm=716\n" "d2 cpus=7 busy_pm=510\n"
#define BATT(f,t,r) "battery: st=4 pct=59 mv=3920 ma=83 temp=" t " fl=" f " cyc=6 ans=" r " to=0 ntf=7\n"
#define RAW(t) "battery-raw: cap=59 g1=0/0 g2=0/0 temp=" t " cur=83 valid=fffff lastto=-1\n"
#define PACK(f) BATT(f,"3100","109") RAW("3100")
#define CT(f,u,t) "charger-thermal: fl=" f " v=33444 q=31000 c=29800 w=31000 chg=34990 usb=" u " lvl=1000 fcc=0/0 sets=0/0 res=0/0 fault=0 ticks=" t "\n"
#define PLUGGED(t) PACK("17") CT("1f00007","34000",t)
#define IDLE CPU("0","0")
#define LOW CPU("1","0")
#define SAFE PACK("11")

static void parser(void) {
    long long n=42;
    CHECK(!value_in(NULL,"r","v",10,&n));
    CHECK(!value_in("r v=2","r","v",8,&n));
    CHECK(!value_in("r v=2","r","v",10,NULL));
    CHECK(!value_in("r v=+1","r","v",10,&n));
    CHECK(value_in("r v=-30\nx v=200","r","v",10,&n) && n==-30);
    CHECK(value_in("r xy= bad zz=1  v=4294967295","r","v",10,&n) && n==4294967295LL);
    CHECK(!value_in("r v=4294967296","r","v",10,&n));
    CHECK(!value_in("r v=3\r","r","v",10,&n));
    CHECK(!value_in("r v=-","r","v",10,&n));
    CHECK(!value_in("r v=1 v=2","r","v",10,&n));
    CHECK(!value_in("r v=1\nr v=1","r","v",10,&n));
    CHECK(!value_in("rr v=1\nr vv=2\n","r","v",10,&n));
    CHECK(!value_in("r v=0xff","r","v",16,&n));
    CHECK(!value_in("r v=-f","r","v",16,&n));
    CHECK(value_in("r v=FFfffFff","r","v",16,&n) && n==4294967295LL);
    CHECK(!value_in("r v=1FFFFFFFF","r","v",16,&n));
    CHECK(!value_in("r v=3.14","r","v",10,&n));
}

static void switches(void) {
    PowerSample s=power_parse(SAFE,IDLE,0);
    CHECK(s.pack_valid && s.observed && !s.charging && !s.external && !s.usb_valid && s.pack_centi==3100);
    CHECK(s.console_ready && s.cpu_busy_pm==716 && s.cpu_power==0 && s.pressure==0);
    CHECK(can_switch(s,1) && !can_switch(s,0) && !can_switch(s,2) && !can_switch(s,-1));
    CHECK(!can_switch(power_parse(SAFE,IDLE,-1),1));
    CHECK(!can_switch(power_parse(SAFE,IDLE,3),1));
    CHECK(!can_switch(power_parse(SAFE,IDLE,1),0));
    CHECK(!can_switch(power_parse(SAFE,CPU("1","1"),1),0));
    CHECK(!can_switch(power_parse(SAFE,CPU("0","2"),0),1));
    CHECK(!can_switch(power_parse(SAFE,CPU("1","3"),1),0));
    CHECK(!can_switch(power_parse(SAFE,CPU("1","4"),1),0));
    CHECK(!can_switch(power_parse(SAFE,CPU("1","5"),1),0));
    CHECK(!can_switch(power_parse(SAFE,CPU("2","0"),2),0));
    CHECK(can_switch(power_parse(SAFE,CPU("2","0"),2),1));
    CHECK(can_switch(power_parse(SAFE,LOW,1),0));
    CHECK(!can_switch(power_parse(NULL,NULL,-1),1));
    CHECK(!can_switch(power_parse(SAFE,NULL,0),1));
    CHECK(!can_switch(power_parse(SAFE,"version=1 available=1 mode=4 panel_off=0 power_mode=0 thermal_level=0 age_ns=3000000001",0),1));
    CHECK(!can_switch(power_parse(SAFE,"version=1 available=1 mode=4 panel_off=1 power_mode=0 thermal_level=0 age_ns=4",0),1));
    CHECK(!can_switch(power_parse(SAFE,"version=2 available=1 mode=4 panel_off=0 power_mode=0 thermal_level=0 age_ns=4",0),1));
    CHECK(!can_switch(power_parse(SAFE,IDLE IDLE,0),1));
    CHECK(!can_switch(power_parse(SAFE SAFE,IDLE,0),1));
    CHECK(!can_switch(power_parse(PACK("ff"),IDLE,0),1));
    CHECK(!can_switch(power_parse(PACK("-1"),IDLE,0),1));
    CHECK(!can_switch(power_parse(PACK("10"),IDLE,0),1));
    CHECK(!can_switch(power_parse(BATT("11","2300","0") RAW("2300"),IDLE,0),1));
    CHECK(!can_switch(power_parse(BATT("11","2300","2") RAW("3000"),IDLE,0),1));
    CHECK(!can_switch(power_parse(BATT("11","2300","2") "battery-raw: temp=2300 valid=1f\n",IDLE,0),1));
    CHECK(!can_switch(power_parse(BATT("11","4200","2") RAW("4200"),IDLE,0),1));
    CHECK(!can_switch(power_parse(BATT("11","-1","2") RAW("-1"),IDLE,0),1));
    CHECK(!can_switch(power_parse(BATT("11","0","2") RAW("-999999"),IDLE,0),1));
    CHECK(power_parse(BATT("11","0","2") RAW("0"),IDLE,0).pack_valid);
    CHECK(!power_parse(BATT("11","9001","3") RAW("9001"),IDLE,0).pack_valid);
    CHECK(!power_parse(BATT("11","-4001","3") RAW("-4001"),IDLE,0).pack_valid);
    CHECK(power_parse(SAFE,IDLE "d2 busy_pm=101\n",0).cpu_busy_pm==-1);
    CHECK(!power_parse(PACK("1f"),IDLE,0).charging);
    CHECK(!power_parse(PACK("13"),IDLE,0).charging);
    CHECK(power_parse(PACK("17"),IDLE,0).charging);
    CHECK(!power_parse(PACK("17") CT("f00007","35987","4"),IDLE,0).usb_valid);
    CHECK(!power_parse(PACK("17") CT("1000007","-999999","4"),IDLE,0).usb_valid);
    CHECK(!power_parse(PACK("17") CT("1000007","30600","0"),IDLE,0).usb_valid);
    CHECK(!power_parse(SAFE CT("1000007","30600","2"),IDLE,0).usb_valid);
    CHECK(!can_switch(power_parse(PACK("17") CT("17","-999999","10"),IDLE,0),1));
    CHECK(!can_switch(power_parse(PACK("17") CT("1000407","38000","10"),IDLE,0),1));
    CHECK(!can_switch(power_parse(PACK("17") CT("1000007","55001","10"),IDLE,0),1));
    CHECK(!can_switch(power_parse(PACK("17") CT("1000007","62000","10"),LOW,1),0));
    CHECK(!can_switch(power_parse(PACK("17"),LOW,1),0));
    CHECK(can_switch(power_parse(PACK("17"),IDLE,0),1));
}

static void freshness(void) {
    PowerSample s;
    ChargeClock c={0};
#define POLL(data,now) do { s=power_parse(data,LOW,1); power_freshness(&s,&c,now); } while (0)
    POLL(PLUGGED("19"),1);
    CHECK(!s.usb_valid && !can_switch(s,0));
    POLL(PLUGGED("21"),5);
    CHECK(s.usb_valid && s.usb_milli==34000 && can_switch(s,0));
    POLL(PLUGGED("21"),13);
    CHECK(!s.usb_valid && !can_switch(s,0));
    POLL(PLUGGED("22"),14);
    CHECK(s.usb_valid && can_switch(s,0));
    POLL(PLUGGED("30"),27);
    CHECK(!s.pack_valid && !can_switch(s,0));
    POLL(BATT("17","3100","120") RAW("3100") CT("1000007","38000","35"),28);
    CHECK(s.pack_valid && s.usb_valid && can_switch(s,0));
    POLL(PLUGGED("1"),31);
    CHECK(!s.usb_valid);
    POLL(SAFE,34);
    CHECK(!s.usb_valid && can_switch(s,0));
    POLL(SAFE,115);
    CHECK(!s.pack_valid && !can_switch(s,0));
    POLL(NULL,119);
    CHECK(!c.known && !c.pack_known);
    POLL(PLUGGED("120"),123);
    CHECK(!s.usb_valid && !can_switch(s,0));
    POLL(PLUGGED("130"),1);
    CHECK(!s.usb_valid && !can_switch(s,0));
#undef POLL
}

int main(void) {
    parser();
    switches();
    freshness();
    printf("PASS %u Sheng Power parser, freshness and mode-safety checks\n",checks);
    return 0;
}
