import fonbet_scanner as F
F.BOARD=False
T=[1_798_200_000.0]; F.time.time=lambda: T[0]
class TG:
    def send(s,t,route=None,chat=None): print(f"TG[{route}]>\n"+t+"\n-----")
class L: pass
line=L()
line.sports={1:{"name":"Хоккей"},11:{"name":"КХЛ","parentId":1},2:{"name":"Теннис"},21:{"name":"ATP. Вена. Хард","parentId":2}}
def setup(hs,sec,dirn,hparts,ts,tparts,fin_h=False,fin_t=False,tp=(1.6,2.3)):
    line.events={100:{"id":100,"sportId":11,"team1":"СКА","team2":"ЦСКА","place":"live","startTime":T[0]-100},
                 200:{"id":200,"sportId":21,"team1":"Медведев Д","team2":"Синнер Я","place":"live"}}
    line.miscs={100:{"score1":hs[0],"score2":hs[1],"timerSeconds":sec,"timerUpdateTimestampMsec":T[0]*1000,"timerDirection":dirn,
                     "comment":"("+" ".join(f"{a}-{b}" for a,b in hparts)+")"+(" итог" if fin_h else "")},
                200:{"score1":ts[0],"score2":ts[1],"comment":"("+" ".join(f"{a}-{b}" for a,b in tparts)+")"+(" итог" if fin_t else " 15-0")}}
    line.factors={100:{921:{"v":2.3},922:{"v":4.2},923:{"v":2.8},930:{"v":1.9,"pt":5.5},931:{"v":1.9}},
                  200:{921:{"v":tp[0]},923:{"v":tp[1]},930:{"v":1.9,"pt":22.5},931:{"v":1.9}}}
hk=F.SportScanner("hockey",F.db_open("hockey"),TG()); tn=F.SportScanner("tennis",F.db_open("tennis"),TG())
steps=[((0,0),30,1,[(0,0)],(0,0),[(0,0)]),
       ((1,0),600,1,[(1,0)],(0,0),[(3,2)]),
       ((1,0),1200,0,[(1,0)],(1,0),[(6,4),(0,0)],False,False,(1.35,3.1)),
       ((1,0),60,1,[(1,0),(0,0)],(1,0),[(6,4),(2,3)]),
       ((1,2),900,1,[(1,0),(0,2)],(1,1),[(6,4),(5,7),(0,0)],False,False,(1.7,2.1)),
       ((1,2),1200,0,[(1,0),(0,2)],(1,1),[(6,4),(5,7),(2,1)]),
       ((2,2),600,1,[(1,0),(0,2),(1,0)],(1,1),[(6,4),(5,7),(4,3)]),
       ((3,2),1150,1,[(1,0),(0,2),(2,0)],(1,1),[(6,4),(5,7),(5,4)]),
       ((3,2),1200,0,[(1,0),(0,2),(2,0)],(2,1),[(6,4),(5,7),(6,4)],True,True)]
for st in steps:
    setup(*st); hk.process(line); tn.process(line); T[0]+=60
# повтор финального тика — дублей быть не должно
setup(*steps[-1]); hk.process(line); tn.process(line)
