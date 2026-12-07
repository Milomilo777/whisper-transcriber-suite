// Read only the string field in the app's indented JSON settings.
// The caller independently verifies that the decoded path is its private cache.
procedure CopyHubCodeUnit(Destination: String; var Source: Word; Size: Cardinal);
  external 'RtlMoveMemory@kernel32.dll stdcall';

function DecodeHubFolderValue(Value: String): String;
var
  I, J, Count, Digit: Integer;
  CodeUnit: Word;
  C, Hex: Char;
  Decoded, Tail, UnitText: String;
begin
  Result := '';
  if (Length(Value) < 2) or (Length(Value) > 6 * 32767 + 3) then Exit;
  if Value[1] <> '"' then Exit;
  SetLength(Decoded, Length(Value));
  Count := 0;
  I := 2;
  while I <= Length(Value) do begin
    C := Value[I];
    if C = '"' then begin
      Tail := Value;
      Delete(Tail, 1, I);
      Tail := Trim(Tail);
      if (Tail = '') or (Tail = ',') then begin
        SetLength(Decoded, Count);
        Result := Decoded;
      end;
      Exit;
    end;
    if C = '\' then begin
      I := I + 1;
      if I > Length(Value) then Exit;
      C := Value[I];
      case C of
        '\', '/': begin end;
        'u': begin
          if I + 4 > Length(Value) then Exit;
          CodeUnit := 0;
          for J := 1 to 4 do begin
            Hex := Value[I + J];
            case Hex of
              '0'..'9': Digit := Ord(Hex) - Ord('0');
              'a'..'f': Digit := Ord(Hex) - Ord('a') + 10;
              'A'..'F': Digit := Ord(Hex) - Ord('A') + 10;
            else
              Exit;
            end;
            CodeUnit := CodeUnit * 16 + Digit;
          end;
          // Pascal Script's Chr takes a byte. Copy the UTF-16 code unit
          // into an allocated one-character Unicode string.
          SetLength(UnitText, 1);
          CopyHubCodeUnit(UnitText, CodeUnit, 2);
          C := UnitText[1];
          I := I + 4;
        end;
      else
        Exit; // other JSON escapes cannot occur in a Windows path
      end;
    end;
    if (C < #32) or (C = '"') then Exit;
    Count := Count + 1;
    Decoded[Count] := C;
    I := I + 1;
  end;
end;

function ExtractHubFolder(): String;
var
  ConfigPath, Line: String;
  Lines: TArrayOfString;
  I: Integer;
begin
  Result := '';
  // platformdirs uses LOCALAPPDATA, and LoadStringsFromFile supports UTF-8.
  ConfigPath := ExpandConstant('{localappdata}\WhisperTranscriberSuite\config.json');
  if not LoadStringsFromFile(ConfigPath, Lines) then Exit;
  for I := 0 to GetArrayLength(Lines) - 1 do begin
    Line := Trim(Lines[I]);
    if Pos('"hub_folder"', Line) <> 1 then Continue;
    // Delete edits the Unicode string without the code-page conversion of Copy.
    Delete(Line, 1, Length('"hub_folder"'));
    Line := Trim(Line);
    if Line = '' then Exit;
    if Line[1] <> ':' then Exit;
    Delete(Line, 1, 1);
    Result := DecodeHubFolderValue(Trim(Line));
    Exit;
  end;
end;
