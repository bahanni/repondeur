# Deplace une fenetre sur le grand ecran (le moniteur HP) et la maximise.
# Rien n'est modifie dans les parametres d'affichage de Windows.
#
#   .\Sur_grand_ecran.ps1 "AI Studio"
#   .\Sur_grand_ecran.ps1                 -> liste les fenetres ouvertes

param([string]$Titre)

Add-Type -AssemblyName System.Windows.Forms

$code = @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public class WinMove {
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr l);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern int GetWindowTextLength(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetAncestor(IntPtr h, uint f);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
}
'@
Add-Type -TypeDefinition $code -Language CSharp
try { [void][WinMove]::SetProcessDPIAware() } catch {}

# --- liste des fenetres visibles qui ont un titre ---
$found = New-Object System.Collections.ArrayList
$cb = [WinMove+EnumProc]{
  param($h, $l)
  if (-not [WinMove]::IsWindowVisible($h)) { return $true }
  if ([WinMove]::GetAncestor($h, 2) -ne $h) { return $true }
  $len = [WinMove]::GetWindowTextLength($h)
  if ($len -le 0) { return $true }
  $sb = New-Object System.Text.StringBuilder ($len + 2)
  [void][WinMove]::GetWindowText($h, $sb, $sb.Capacity)
  $t = $sb.ToString().Trim()
  if ($t.Length -eq 0 -or $t -eq 'Program Manager') { return $true }
  $r = New-Object WinMove+RECT
  if (-not [WinMove]::GetWindowRect($h, [ref]$r)) { return $true }
  if (($r.Right - $r.Left) -lt 150 -or ($r.Bottom - $r.Top) -lt 100) { return $true }
  [void]$found.Add([pscustomobject]@{ Handle = $h; Titre = $t })
  return $true
}
[void][WinMove]::EnumWindows($cb, [IntPtr]::Zero)

if ([string]::IsNullOrWhiteSpace($Titre)) {
  Write-Output "Fenetres ouvertes (donne un bout du titre en argument) :"
  $found | ForEach-Object { "  - " + $_.Titre }
  return
}

# Important : on ignore la fenetre du miroir, dont le titre contient le nom de la
# fenetre source — sinon le script deplacerait le miroir au lieu de la vraie fenetre.
# Et on prefere une correspondance exacte, puis le titre le plus court.
$cible = $found |
  Where-Object { $_.Titre -notlike '*Repondeur Mirror*' -and $_.Titre -like "*$Titre*" } |
  Sort-Object `
    @{ Expression = { if ($_.Titre -eq $Titre) { 0 } elseif ($_.Titre -like "$Titre*") { 1 } else { 2 } } },
    @{ Expression = { $_.Titre.Length } } |
  Select-Object -First 1

if (-not $cible) {
  Write-Output "Aucune fenetre dont le titre contient '$Titre'. Fenetres ouvertes :"
  $found | ForEach-Object { "  - " + $_.Titre }
  return
}

# --- le grand ecran = le plus large qui n'est pas le principal, sinon le plus large ---
$ecrans = [System.Windows.Forms.Screen]::AllScreens
$grand = $ecrans | Where-Object { -not $_.Primary } | Sort-Object { $_.Bounds.Width } -Descending | Select-Object -First 1
if (-not $grand) { $grand = $ecrans | Sort-Object { $_.Bounds.Width } -Descending | Select-Object -First 1 }

$b = $grand.WorkingArea
$h = $cible.Handle

[void][WinMove]::ShowWindow($h, 9)                                    # SW_RESTORE : il faut dé-maximiser avant de déplacer
[void][WinMove]::SetWindowPos($h, [IntPtr]::Zero, $b.X + 40, $b.Y + 40, [int]($b.Width * 0.7), [int]($b.Height * 0.7), 0x0040)
Start-Sleep -Milliseconds 250
[void][WinMove]::ShowWindow($h, 3)                                    # SW_MAXIMIZE
[void][WinMove]::SetForegroundWindow($h)
Start-Sleep -Milliseconds 300

$r = New-Object WinMove+RECT
[void][WinMove]::GetWindowRect($h, [ref]$r)
Write-Output ("'{0}' -> X={1} Y={2} largeur={3} hauteur={4}" -f $cible.Titre, $r.Left, $r.Top, ($r.Right - $r.Left), ($r.Bottom - $r.Top))
Write-Output ("Grand ecran attendu : X={0} Y={1} largeur={2} hauteur={3}" -f $b.X, $b.Y, $b.Width, $b.Height)
Write-Output "Pour grossir le texte dans la fenetre : Ctrl et +  (Ctrl et 0 remet a zero)"
