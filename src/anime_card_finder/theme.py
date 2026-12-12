"""Graphite editing desk."""
import tkinter as tk
from tkinter import ttk
import ctypes
from . import match as m

BG='#101113'
PANEL='#1b1d20'
SURFACE='#292c30'
BORDER='#373a3f'
FIELD='#121416'
WHITE='#f1f2f3'
SUB='#a6aab2'
LIME='#bafa65'
INK='#10180c'
FONT='Microsoft YaHei UI'


def setup(root):
    root.configure(bg=BG)
    root.option_add('*Toplevel.background',PANEL)
    root.option_add('*TCombobox*Listbox.background',SURFACE)
    root.option_add('*TCombobox*Listbox.foreground',WHITE)
    root.option_add('*TCombobox*Listbox.selectBackground','#43523b')
    root.option_add('*TCombobox*Listbox.selectForeground',LIME)
    style=ttk.Style(root)
    style.theme_use('clam')
    compact=root.winfo_screenheight()<850
    size=9 if compact else 10
    style.configure('.',font=(FONT,size),background=PANEL,foreground=WHITE,fieldbackground=FIELD,
        troughcolor=FIELD,bordercolor=BORDER,darkcolor=PANEL,lightcolor=PANEL,arrowcolor=SUB,
        focuscolor=SUB,selectbackground='#46593c',selectforeground=WHITE)
    style.configure('Shell.TFrame',background=BG)
    style.configure('Panel.TFrame',background=PANEL)
    style.configure('TLabel',background=PANEL,foreground='#dadddf')
    style.configure('Title.TLabel',background=BG,foreground=WHITE,font=(FONT,14,'bold'))
    style.configure('Version.TLabel',background=BG,foreground=LIME,font=('Consolas',10,'bold'))
    style.configure('Heading.TLabel',foreground=WHITE,font=(FONT,size+1,'bold'))
    style.configure('Hint.TLabel',foreground=SUB,font=(FONT,9))
    style.configure('Time.TLabel',foreground=LIME,font=('Consolas',12,'bold'))
    style.configure('Status.TLabel',background=BG,foreground=SUB,font=(FONT,9))
    style.configure('TButton',width=0,padding=(8,3 if compact else 5),borderwidth=1,relief='flat',
        background=SURFACE,bordercolor=BORDER,darkcolor=SURFACE,lightcolor=SURFACE,foreground=WHITE)
    for name,normal,hover,pressed,fg in [('TButton',SURFACE,'#363a40','#484d54',WHITE),
         ('Primary.TButton',LIME,'#ceff90','#99d94c',INK),('Play.TButton','#394b31','#50663c','#293c22',LIME),
         ('Nav.TButton',BG,PANEL,SURFACE,'#c5cad1')]:
        style.configure(name,background=normal,foreground=fg,bordercolor=normal,lightcolor=normal,darkcolor=normal)
        colors=[('disabled',PANEL),('pressed',pressed),('active',hover),('!disabled',normal)]
        style.map(name,background=colors,lightcolor=colors,darkcolor=colors,bordercolor=colors,
                  foreground=[('disabled','#787d84'),('!disabled',fg)])
    style.configure('Primary.TButton',font=(FONT,size,'bold'))
    style.configure('TCheckbutton',indicatorbackground=FIELD,indicatorforeground=INK,foreground='#c4c8ce')
    style.map('TCheckbutton',background=[('active',PANEL)],indicatorbackground=[('selected',LIME),('active',SURFACE)],
              foreground=[('disabled',SUB),('selected',LIME)])
    for name in ['TEntry','TCombobox']:
        style.configure(name,padding=(6,3),fieldbackground=FIELD,insertcolor=WHITE,
                        darkcolor=FIELD,lightcolor=FIELD,arrowcolor=WHITE)
        style.map(name,fieldbackground=[('readonly',FIELD),('!disabled',FIELD)],
                  foreground=[('disabled',SUB),('readonly',WHITE)],bordercolor=[('focus',LIME),('!focus',BORDER)],
                  background=[('active',SURFACE),('!active',FIELD)],arrowcolor=[('!disabled',SUB)])
    style.configure('Treeview',rowheight=25 if compact else 30,background=FIELD,fieldbackground=FIELD,
                    borderwidth=0,foreground='#d7dade',lightcolor=FIELD,darkcolor=FIELD)
    style.map('Treeview',background=[('selected','#344530')],foreground=[('selected','#dbffac')])
    style.configure('Treeview.Heading',background=SURFACE,padding=(5,4),foreground=SUB,
                    relief='flat',font=(FONT,9),lightcolor=SURFACE,darkcolor=SURFACE)
    style.map('Treeview.Heading',background=[('active',BORDER)])
    style.configure('Vertical.TScrollbar',background=BORDER,arrowsize=11,borderwidth=0)
    style.map('Vertical.TScrollbar',background=[('active','#636a74'),('!active','#41464e')])
    style.configure('Horizontal.TScale',background=LIME,lightcolor=LIME,darkcolor=LIME,
                    troughcolor=FIELD,bordercolor=FIELD,sliderlength=13)
    style.map('Horizontal.TScale',background=[('disabled',BORDER),('active',WHITE)])
    if root.tk.call('tk','windowingsystem')=='win32':
        try:
            hwnd=ctypes.windll.user32.GetParent(root.winfo_id())
            ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd),20,ctypes.byref(ctypes.c_int(1)),4)
        except (AttributeError,OSError): pass


def mark(parent):
    c=tk.Canvas(parent,width=36,height=36,bg=BG,highlightthickness=0)
    for i in (0,1,2):
        x=3+7*i
        c.create_polygon(x,30,x+8,6,x+13,6,x+5,30,fill=LIME)
    c.pack(side='left',padx=(0,6))


def placeholder(c,index):
    w,h=m.PREVIEW_WIDTH,m.PREVIEW_HEIGHT
    w=max(w,c.winfo_width())
    x,y=w//2,h//2-12
    c.delete('all')
    for i in (-1,1):
        for j in (-1,1):
            a,b=x+i*(w//2-14),h//2+j*(h//2-14)
            c.create_line(a-i*11,b,a,b,a,b-j*11,fill='#393e44',width=2)
    c.create_rectangle(x-19,y-13,x+19,y+13,outline='#686e77',width=2)
    if index:
        c.create_polygon(x-4,y-7,x+7,y,x-4,y+7,fill='#a4acb5')
    else:
        c.create_line(x-7,y,x+7,y,fill='#a4acb5',width=2)
        c.create_line(x,y-7,x,y+7,fill='#a4acb5',width=2)
    c.create_text(x,y+35,text=('添加本地参考','选择高清正片')[index],fill=SUB,font=(FONT,10))
