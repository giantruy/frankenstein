# Renders the fictional "scanned" volunteer forms described in tools/forms_spec.json.
# Windows only (System.Drawing). The rendered PNGs are committed, so other machines never need this.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$specPath = Join-Path $PSScriptRoot 'forms_spec.json'
$specs = Get-Content $specPath -Raw | ConvertFrom-Json

foreach ($s in $specs) {
    $W = 1000; $H = 1294
    $page = New-Object System.Drawing.Bitmap $W, $H
    $g = [System.Drawing.Graphics]::FromImage($page)
    $g.SmoothingMode = 'AntiAlias'; $g.TextRenderingHint = 'AntiAlias'
    $g.Clear([System.Drawing.Color]::FromArgb(252, 251, 246))

    $ink = New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(25, 25, 25))
    $blue = New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(28, 48, 150))
    $grayPen = New-Object System.Drawing.Pen ([System.Drawing.Color]::FromArgb(90, 90, 90)), 2
    $fTitle = New-Object System.Drawing.Font 'Arial', 26, ([System.Drawing.FontStyle]::Bold), ([System.Drawing.GraphicsUnit]::Pixel)
    $fSub = New-Object System.Drawing.Font 'Arial', 22, ([System.Drawing.FontStyle]::Regular), ([System.Drawing.GraphicsUnit]::Pixel)
    $fLabel = New-Object System.Drawing.Font 'Arial', 24, ([System.Drawing.FontStyle]::Bold), ([System.Drawing.GraphicsUnit]::Pixel)
    $fSmall = New-Object System.Drawing.Font 'Arial', 18, ([System.Drawing.FontStyle]::Italic), ([System.Drawing.GraphicsUnit]::Pixel)
    $fHand = New-Object System.Drawing.Font $s.font, 34, ([System.Drawing.FontStyle]::Regular), ([System.Drawing.GraphicsUnit]::Pixel)

    $g.DrawString($s.club.ToUpper(), $fTitle, $ink, 70, 70)
    $g.DrawString('Volunteer Availability Form', $fTitle, $ink, 70, 112)
    $g.DrawString("Event: $($s.event) - $($s.date)", $fSub, $ink, 70, 165)
    $g.DrawString('(Fictional form for the BCHacks Afterlife demo)', $fSmall, $ink, 70, 198)
    $g.DrawLine($grayPen, 70, 240, 930, 240)

    $rows = @(
        @('Name:', $s.name),
        @('Preferred role:', $s.role),
        @('Available from:', $s.start),
        @('Available until:', $s.end),
        @('Phone:', $s.phone),
        @('Signature:', '')
    )
    $y = 320
    foreach ($r in $rows) {
        $g.DrawString($r[0], $fLabel, $ink, 70, $y)
        $g.DrawLine($grayPen, 330, $y + 34, 930, $y + 34)
        if ($r[1]) { $g.DrawString($r[1], $fHand, $blue, 345, $y - 14) }
        $y += 100
    }
    # signature scribble
    $sig = New-Object System.Drawing.Font 'Segoe Script', 30, ([System.Drawing.FontStyle]::Italic), ([System.Drawing.GraphicsUnit]::Pixel)
    $g.DrawString(($s.name.Split(' ')[0]), $sig, $blue, 360, 805)
    $g.DrawString('Return this form to the planning team at least one week before the event.', $fSmall, $ink, 70, 960)
    $g.DrawString('Office use: received ____  entered ____', $fSmall, $ink, 70, 1000)

    # "scan" effects: rotate slightly, add speckle noise and a faint edge shadow
    $out = New-Object System.Drawing.Bitmap $W, $H
    $g2 = [System.Drawing.Graphics]::FromImage($out)
    $g2.Clear([System.Drawing.Color]::FromArgb(236, 235, 230))
    $g2.InterpolationMode = 'HighQualityBicubic'
    $g2.TranslateTransform($W / 2, $H / 2); $g2.RotateTransform([single]$s.angle); $g2.TranslateTransform(-$W / 2, -$H / 2)
    $g2.DrawImage($page, 0, 0)
    $g2.ResetTransform()
    $rng = New-Object System.Random ([int]$s.seed)
    for ($i = 0; $i -lt 2500; $i++) {
        $c = $rng.Next(120, 200)
        $b = New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(90, $c, $c, $c))
        $g2.FillRectangle($b, $rng.Next(0, $W), $rng.Next(0, $H), $rng.Next(1, 3), $rng.Next(1, 3))
        $b.Dispose()
    }
    $shadow = New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(40, 0, 0, 0))
    $g2.FillRectangle($shadow, 0, 0, 14, $H)
    $target = if ([IO.Path]::IsPathRooted($s.out)) { $s.out } else { Join-Path (Split-Path $PSScriptRoot -Parent) $s.out }
    $out.Save($target, [System.Drawing.Imaging.ImageFormat]::Png)
    $g.Dispose(); $g2.Dispose(); $page.Dispose(); $out.Dispose()
    Write-Output "rendered $($s.out | Split-Path -Leaf) ($($s.name))"
}
