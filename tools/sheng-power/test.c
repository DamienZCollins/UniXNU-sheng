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
#define RAW_DATA(t,v,extra) "battery-raw: cap=5900 g1=0/0 g2=0/0 temp=" t " cur=-83000 valid=" v " lastto=-1" extra "\n"
#define SOURCE(on) "charger: on=" on " type=1 icl=900 auth=253c1f17\n"
#define MEASURE(t,age,on) RAW_DATA(t,"fffff"," temp_age_ms=" age " inhibited=0") SOURCE(on)
#define RAW(t) MEASURE(t,"50","0")
#define PACK(f) BATT(f,"3100","109") MEASURE("3100","50","1")
#define CT(f,u,t) "charger-thermal: fl=" f " v=33444 q=31000 c=29800 w=31000 chg=34990 usb=" u " lvl=1000 fcc=0/0 sets=0/0 res=0/0 fault=0 ticks=" t "\n"
#define PLUGGED(t) PACK("17") CT("1f00007","34000",t)
#define IDLE CPU("0","0")
#define LOW CPU("1","0")
#define SAFE BATT("11","3100","109") RAW("3100")
#define LEGACY BATT("11","3100","109") RAW_DATA("3100","fffff","") SOURCE("0")
#define AGED(f,r,age,on) BATT(f,"3100",r) MEASURE("3100",age,on)

static void parser(void) {
    long long n=42;
    CHECK(power_text_valid(IDLE,sizeof(IDLE),3072));
    CHECK(power_text_valid(SAFE,sizeof(SAFE),sizeof(SAFE)));
    CHECK(!power_text_valid(IDLE,strlen(IDLE),3072));
    CHECK(!power_text_valid(SAFE,sizeof(SAFE),sizeof(SAFE)-1));
    CHECK(!power_text_valid(SAFE "\0tail",sizeof(SAFE "\0tail"),2048));
    CHECK(!power_text_valid(NULL,2,2));
    CHECK(!power_text_valid("",0,2));
    CHECK(!power_text_valid("",1,2));
    CHECK(!value_in(NULL,"r","v",10,&n));
    CHECK(!value_in("r v=2","r","v",8,&n));
    CHECK(!value_in("r v=2","r","v",10,NULL));
    CHECK(!value_in("r v=+1","r","v",10,&n));
    CHECK(value_in("r v=-30\nx v=200","r","v",10,&n) && n==-30);
    CHECK(value_in("r xy= bad zz=1  v=4294967295","r","v",10,&n) && n==4294967295LL);
    CHECK(!value_in("r v=4294967296","r","v",10,&n));
    CHECK(!value_in("r v=3\r","r","v",10,&n));
    CHECK(!value_in("r v=-","r","v",10,&n));
    CHECK(!value_in("r v=-0","r","v",10,&n));
    CHECK(!value_in("r v=1 v=2","r","v",10,&n));
    CHECK(!value_in("r v=1 v","r","v",10,&n));
    CHECK(!value_in("r v v=2","r","v",10,&n));
    CHECK(!value_in("r v=1\nr v=1","r","v",10,&n));
    CHECK(!value_in("rr v=1\nr vv=2\n","r","v",10,&n));
    CHECK(!value_in("r v=0xff","r","v",16,&n));
    CHECK(!value_in("r v=-f","r","v",16,&n));
    CHECK(value_in("r v=FFfffFff","r","v",16,&n) && n==4294967295LL);
    CHECK(!value_in("r v=1FFFFFFFF","r","v",16,&n));
    CHECK(!value_in("r v=3.14","r","v",10,&n));
}

static PowerSample with_sensors(PowerSample s) {
    power_soc(&s,"version=1 age_ms=100 cpu_mc=45200 gpu_mc=40100 mem_mc=42300 pressure=0 over=0");
    return s;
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
    CHECK(!can_switch(power_parse(SAFE,LOW,1),0));
    CHECK(can_switch(with_sensors(power_parse(SAFE,LOW,1)),0));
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
    CHECK(!can_switch(power_parse(BATT("11","2300","2") RAW_DATA("2300","9f"," temp_age_ms=50") SOURCE("0"),IDLE,0),1));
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
    CHECK(!power_parse(PACK("17") CT("f00007","35987","4"),IDLE,0).tick);
    CHECK(!power_parse(PACK("17") CT("1000007","-999999","4"),IDLE,0).tick);
    CHECK(!power_parse(PACK("17") CT("1000007","30600","0"),IDLE,0).tick);
    CHECK(!power_parse(PACK("17") CT("1000003","30600","1"),IDLE,0).tick);
    CHECK(!can_switch(power_parse(PACK("17") CT("1000003","55001","1"),IDLE,0),1));
    CHECK(!power_parse(SAFE CT("1000007","30600","2"),IDLE,0).tick);
    CHECK(!can_switch(power_parse(PACK("17") CT("17","-999999","10"),IDLE,0),1));
    CHECK(!can_switch(power_parse(PACK("17") CT("1000407","38000","10"),IDLE,0),1));
    CHECK(!can_switch(power_parse(PACK("17") CT("1000007","55001","10"),IDLE,0),1));
    CHECK(!can_switch(power_parse(PACK("17") CT("1000007","62000","10"),LOW,1),0));
    CHECK(!can_switch(power_parse(PACK("17"),LOW,1),0));
    CHECK(can_switch(power_parse(PACK("17"),IDLE,0),1));
    CHECK(!can_switch(power_parse(PLUGGED("1"),LOW,1),0));
}

static void capacity(void) {
#define CAPACITY(field,mask) "battery: st=4 " field " temp=3100 fl=11 ans=8\n" \
    RAW_DATA("3100",mask," temp_age_ms=5 inhibited=-1") SOURCE("0")
    PowerSample s=power_parse(CAPACITY("pct=-1","a1"),IDLE,0);
    CHECK(s.pack_valid && s.source_known && !s.capacity_known && !s.console_ready);
    CHECK(!can_switch(s,1) && power_mode_confirmed(s));
    CHECK(!can_switch(power_parse(CAPACITY("pct=-1","fffff"),LOW,1),0));
    CHECK(!can_switch(power_parse(CAPACITY("pct=-2","fffff"),IDLE,0),1));
    CHECK(!can_switch(power_parse(CAPACITY("pct=101","fffff"),IDLE,0),1));
    CHECK(!can_switch(power_parse(CAPACITY("pct=1 pct=2","fffff"),IDLE,0),1));
    CHECK(!can_switch(power_parse(CAPACITY("","fffff"),IDLE,0),1));
    CHECK(!can_switch(power_parse(CAPACITY("pct=0","a1"),IDLE,0),1));
    CHECK(!can_switch(power_parse(CAPACITY("pct=0","e0a1"),IDLE,0),1));
    CHECK(power_parse(CAPACITY("pct=0","a5"),IDLE,0).capacity_known);
    CHECK(can_switch(power_parse(CAPACITY("pct=100","a5"),IDLE,0),1));
    CHECK(can_switch(with_sensors(power_parse(CAPACITY("pct=45","1e0a1"),LOW,1)),0));
#undef CAPACITY
}

static void pack_freshness(void) {
    PowerSample s=power_parse(LEGACY,LOW,1);
    CHECK(s.observed && s.source_known && s.mode==1 && s.cpu_busy_pm==716);
    CHECK(!s.pack_age_supported && !s.pack_valid && !s.console_ready && !can_switch(s,0));
    CHECK(!can_switch(power_parse(LEGACY,IDLE,0),1));
    CHECK(!can_switch(power_parse(AGED("11","10","-1","0"),IDLE,0),1));
    CHECK(!can_switch(power_parse(AGED("11","10","0junk","0"),IDLE,0),1));
    CHECK(!can_switch(power_parse(AGED("11","10","4294967296","0"),IDLE,0),1));
    CHECK(!can_switch(power_parse(AGED("11","10","1 temp_age_ms=0","0"),IDLE,0),1));
    CHECK(can_switch(power_parse(AGED("11","10","0","0"),IDLE,0),1));
    CHECK(can_switch(with_sensors(power_parse(AGED("11","10","80000","0"),LOW,1)),0));
    CHECK(!can_switch(power_parse(AGED("11","10","80001","0"),LOW,1),0));
    CHECK(power_parse(AGED("11","10","80001","0"),LOW,1).pack_stale);
    CHECK(can_switch(power_parse(AGED("17","10","25000","1"),IDLE,0),1));
    CHECK(!can_switch(power_parse(AGED("17","10","25001","1"),IDLE,0),1));
    CHECK(!can_switch(power_parse(AGED("17","10","5","0"),IDLE,0),1));
    CHECK(!can_switch(power_parse(AGED("11","10","5","1"),LOW,1),0));
    CHECK(!can_switch(power_parse(AGED("11","10","5","-1"),LOW,1),0));
    CHECK(!can_switch(power_parse(AGED("15","10","5","0"),LOW,1),0));
    CHECK(!can_switch(power_parse(AGED("19","10","5","0"),LOW,1),0));
    CHECK(!can_switch(power_parse(BATT("11","3100","10") RAW_DATA("3100","b1"," temp_age_ms=5 inhibited=1") SOURCE("0"),LOW,1),0));
    CHECK(!can_switch(power_parse(BATT("17","3100","10") RAW_DATA("3100","b1"," temp_age_ms=5 inhibited=1") SOURCE("1"),IDLE,0),1));
    CHECK(!can_switch(power_parse(BATT("11","3100","10") RAW_DATA("3100","b1"," temp_age_ms=5 inhibited=2") SOURCE("0"),LOW,1),0));
    CHECK(can_switch(power_parse(BATT("13","3100","10") RAW_DATA("3100","b5"," temp_age_ms=5 inhibited=1") SOURCE("1"),IDLE,0),1));
    CHECK(!can_switch(power_parse(SAFE SOURCE("0"),LOW,1),0));
    CHECK(!can_switch(power_parse(BATT("11","3100","10") RAW_DATA("3100","21"," temp_age_ms=5") SOURCE("0"),LOW,1),0));
    CHECK(!power_parse(BATT("17","3100","10") RAW_DATA("3100","a0"," temp_age_ms=5") SOURCE("1"),LOW,1).charging);
    CHECK(!can_switch(power_parse(BATT("11","0","2") RAW("0"),IDLE,0),1));
    CHECK(can_switch(power_parse(BATT("11","4199","2") RAW("4199"),IDLE,0),1));
    CHECK(power_parse(BATT("11","-4000","3") RAW("-4000"),IDLE,0).pack_valid);
    CHECK(power_parse(BATT("11","9000","3") RAW("9000"),IDLE,0).pack_valid);
}

static void freshness(void) {
    PowerSample s;
    ChargeClock c={0};
#define POLL(data,now) do { s=with_sensors(power_parse(data,LOW,1)); power_freshness(&s,&c,now); } while (0)
    POLL(PLUGGED("19"),1);
    CHECK(!s.usb_valid && !can_switch(s,0));
    POLL(PLUGGED("21"),5);
    CHECK(s.usb_valid && s.usb_milli==34000 && can_switch(s,0));
    POLL(PLUGGED("21"),12);
    CHECK(s.usb_valid && can_switch(s,0));
    POLL(PLUGGED("21"),12.01);
    CHECK(!s.usb_valid && !can_switch(s,0));
    POLL(PLUGGED("22"),14);
    CHECK(s.usb_valid && can_switch(s,0));
    POLL(PLUGGED("30"),27);
    CHECK(!s.usb_valid && !can_switch(s,0));
    POLL(AGED("17","10","25001","1") CT("1000007","38000","31"),28);
    CHECK(!s.pack_valid && s.usb_valid && !can_switch(s,0));
    POLL(AGED("17","11","26001","1") CT("1000007","38000","32"),29);
    CHECK(!s.pack_valid && s.usb_valid && !can_switch(s,0));
    POLL(AGED("17","12","0","1") CT("1000007","55000","33"),30);
    CHECK(s.pack_valid && s.usb_valid && can_switch(s,0));
    POLL(PLUGGED("1"),31);
    CHECK(!s.usb_valid);
    POLL(PACK("17") CT("1000007","-999999","2"),32);
    CHECK(!s.usb_valid && !c.known);
    POLL(PLUGGED("3"),33);
    CHECK(!s.usb_valid && !can_switch(s,0));
    POLL(SAFE,34);
    CHECK(!s.usb_valid && can_switch(s,0));
    POLL(AGED("11","10","81000","0"),115);
    CHECK(!s.pack_valid && !can_switch(s,0));
    POLL(AGED("11","11","82000","0"),116);
    CHECK(!s.pack_valid && !can_switch(s,0));
    POLL(NULL,119);
    CHECK(!c.known && !s.pack_valid);
    POLL(PLUGGED("120"),123);
    CHECK(!s.usb_valid && !can_switch(s,0));
    POLL(PLUGGED("130"),1);
    CHECK(!s.usb_valid && !can_switch(s,0));
#undef POLL
}

static void confirmation(void) {
    PowerSample s=power_parse(SAFE,LOW,1);
    CHECK(!power_mode_confirmed((PowerSample){0}));
    CHECK(power_confirmation(s,1,0)==PowerConfirmed);
    CHECK(power_confirmation(s,1,11.99)==PowerConfirmed);
    CHECK(power_confirmation(s,0,3)==PowerWaiting);
    CHECK(power_confirmation(s,1,12)==PowerTimedOut);
    CHECK(power_confirmation(s,1,-1)==PowerTimedOut);
    CHECK(power_confirmation(power_parse(SAFE,IDLE,1),1,1)==PowerWaiting);
    CHECK(power_confirmation(power_parse(SAFE,NULL,0),0,1)==PowerWaiting);
    CHECK(power_confirmation(power_parse(SAFE,IDLE,-1),0,1)==PowerWaiting);
    CHECK(power_confirmation(power_parse(SAFE,LOW "version=1 available=0",1),1,1)==PowerWaiting);
    CHECK(power_confirmation(power_parse(NULL,LOW,1),1,1)==PowerConfirmed);
}

static void silicon(void) {
    const char *good="version=1 age_ms=1000 cpu_mc=47300 gpu_mc=39800 mem_mc=37200 pressure=0 over=0";
    PowerSample s=power_parse(SAFE,LOW,1);
    power_soc(&s,good);
    CHECK(!s.soc_incomplete && can_switch(s,0));
    CHECK(s.cpu_temp_valid && s.cpu_mc==47300 && s.gpu_temp_valid && s.gpu_mc==39800);
    CHECK(s.mem_temp_valid && s.mem_mc==37200);
    const char *bad[]={NULL,"","version=1 age_ms=0",
        "version=1 age_ms=1001 cpu_mc=47300 gpu_mc=39800 mem_mc=37200 pressure=0 over=0",
        "version=1 age_ms=5 cpu_mc=-2147483648 gpu_mc=39800 mem_mc=37200 pressure=0 over=0",
        "version=1 age_ms=5 cpu_mc=46000 gpu_mc=-2147483648 mem_mc=37200 pressure=0 over=0",
        "version=1 age_ms=5 cpu_mc=46000 gpu_mc=38000 mem_mc=0 mem_mc=1 pressure=0 over=0",
        "version=1 age_ms=5 cpu_mc=46000 gpu_mc=38000 mem_mc=42000 pressure=5 over=0",
        "version=1 age_ms=-1 cpu_mc=46000 gpu_mc=38000 mem_mc=42000 pressure=0 over=1"};
    for (unsigned i=0;i<sizeof bad/sizeof bad[0];++i) {
        power_soc(&s,bad[i]);
        CHECK(s.soc_incomplete && !can_switch(s,0));
    }
    power_soc(&s,"version=1 age_ms=0 cpu_mc=96000 gpu_mc=81000 mem_mc=40000 pressure=0 over=1");
    CHECK(s.hot && !can_switch(s,0));
    s=power_parse(SAFE,LOW,1);
    power_soc(&s,"version=1 age_ms=0 cpu_mc=96000 gpu_mc=81000 mem_mc=40000 pressure=3 over=0");
    CHECK(s.hot && s.pressure==3 && !can_switch(s,0));
    s=power_parse(SAFE,CPU("1","4"),1);
    power_soc(&s,good);
    CHECK(s.hot && s.pressure==4);
    s=power_parse(SAFE,NULL,1);
    power_soc(&s,"version=1 age_ms=0 cpu_mc=96000 gpu_mc=81000 mem_mc=40000 pressure=3 over=0");
    CHECK(s.hot && s.pressure==3 && !can_switch(s,0));
    s=power_parse(SAFE,IDLE,0);
    power_soc(&s,NULL);
    CHECK(s.pressure==-1 && can_switch(s,1));
}

int main(void) {
    parser();
    silicon();
    switches();
    capacity();
    pack_freshness();
    freshness();
    confirmation();
    printf("PASS %u Sheng Power parser, freshness and mode-safety checks\n",checks);
    return 0;
}
