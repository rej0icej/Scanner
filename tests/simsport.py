import fonbet_scanner as F
F.BOARD=False
T=[1_798_100_000.0]; F.time.time=lambda: T[0]
class TG:
    def send(s,t,route=None,chat=None): print(f"TG[{route}]>", t.replace("\n"," | ")[:300])
class L: pass
line=L()
line.sports={1:{"name":"Хоккей"},11:{"name":"КХЛ","parentId":1},2:{"name":"Теннис"},21:{"name":"ATP. Открытый чемпионат Австралии (Большого шлема)","parentId":2},3:{"name":"Настольный теннис"},31:{"name":"Лига Про","parentId":3}}
def setup(h_score, h_sec, h_dir, h_parts, p1, p2, t_sets, t_parts, tp1, tp2):
    line.events={100:{"id":100,"sportId":11,"team1":"СКА","team2":"ЦСКА","place":"live","startTime":T[0]-3000},
                 200:{"id":200,"sportId":21,"team1":"Медведев Д","team2":"Синнер Я","place":"live"},
                 300:{"id":300,"sportId":11,"team1":"Ак Барс","team2":"Динамо М","place":"line","startTime":T[0]+600}}
    line.miscs={100:{"score1":h_score[0],"score2":h_score[1],"timerSeconds":h_sec,"timerUpdateTimestampMsec":T[0]*1000,"timerDirection":h_dir,"comment":"("+" ".join(f"{a}-{b}" for a,b in h_parts)+")"},
                200:{"score1":t_sets[0],"score2":t_sets[1],"comment":"("+" ".join(f"{a}-{b}" for a,b in t_parts)+") 15-30"}}
    line.factors={100:{921:{"v":p1},922:{"v":4.2},923:{"v":p2},930:{"v":1.9,"pt":5.5},931:{"v":1.9}},
                  200:{921:{"v":tp1},923:{"v":tp2}},
                  300:{921:{"v":2.2},922:{"v":4.1},923:{"v":2.9},930:{"v":1.85,"pt":5.5},931:{"v":1.95}}}
hk=F.SportScanner("hockey",F.db_open("hockey"),TG()); tn=F.SportScanner("tennis",F.db_open("tennis"),TG())
setup((0,0),300,1,[(0,0)],2.3,2.8,(0,0),[(2,2)],1.8,2.0); hk.process(line); tn.process(line); T[0]+=60
print("minute", hk.last[100]["minute"])
setup((0,0),540,1,[(0,0)],2.3,2.8,(0,0),[(4,4)],1.8,2.0); hk.process(line); tn.process(line); T[0]+=60
for k in range(4):
    setup((0,0),600+k*30,1,[(0,0)],2.3-0.15*k,2.8+0.2*k,(1,0),[(6,4),(1,1)],1.5-0.1*k,2.6+0.3*k); hk.process(line); tn.process(line); T[0]+=60
setup((1,0),1200,0,[(1,0)],1.6,4.5,(1,0),[(6,4),(3,1)],1.3,3.4); hk.process(line); tn.process(line); T[0]+=70
setup((1,0),0,0,[(1,0),(0,0)],1.6,4.5,(1,0),[(6,4),(3,1)],1.3,3.4); hk.process(line); tn.process(line); T[0]+=70
setup((1,0),0,0,[(1,0),(0,0)],1.6,4.5,(1,0),[(6,4),(3,1)],1.3,3.4); hk.process(line); tn.process(line)
print("minute after 1st period", hk.last[100]["minute"])
print(F.sport_view(hk), F.sport_view(tn))
