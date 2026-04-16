import os
from pathlib import Path
import shutil
import pandas as pd
from datetime import datetime, time
from dateutil.relativedelta import relativedelta

def get_recent_open_files(base_path=None, months=3):
    """
    Mengembalikan list path file Excel (.xlsx atau .xls) yang namanya mengandung 'OPEN' atau 'LOAD'
    dari folder 3 bulan terakhir berdasarkan tanggal sekarang.

    Args:
        base_path (str): Path dasar; jika None akan membaca BOT_INPUT_BASE_PATH
        months (int): Jumlah bulan terakhir, default 3

    Returns:
        list: List of absolute paths to matching Excel files
    """
    if not base_path:
        base_path = os.getenv("BOT_INPUT_BASE_PATH")
    if not base_path:
        raise ValueError("base_path is required. Set BOT_INPUT_BASE_PATH or pass base_path explicitly.")

    month_names = {
        1: "JANUARI",
        2: "FEBRUARI",
        3: "MARET",
        4: "APRIL",
        5: "MEI",
        6: "JUNI",
        7: "JULI",
        8: "AGUSTUS",
        9: "SEPTEMBER",
        10: "OKTOBER",
        11: "NOVEMBER",
        12: "DESEMBER"
    }

    now = datetime.now()
    excel_files = []

    for i in range(months):
        target_date = now - relativedelta(months=i)
        folder_name = f"{target_date.month}. {month_names[target_date.month]} {target_date.year}"
        folder_path = os.path.join(base_path, str(target_date.year), folder_name)

        if os.path.exists(folder_path):
            try:
                for file in os.listdir(folder_path):
                    if file.startswith('~$'):
                        continue  # Skip temporary Excel files
                    if file.lower().endswith(('.xlsx', '.xls')):
                        if 'OPEN' in file.upper() or 'LOAD' in file.upper():
                            excel_files.append(os.path.join(folder_path, file))
            except PermissionError:
                # Skip jika tidak ada akses
                continue
    
    print(f"Found {len(excel_files)} matching Excel files:")
    for file in excel_files:
        print(file)

    return excel_files

def get_data_from_file(file_path, col_name='AWB', where=None):
    """
    Mengambil nilai unik dari kolom tertentu dari file Excel yang diberikan, dengan filter opsional.

    Args:
        file_path (str): Path ke file Excel
        col_name (str): Nama kolom untuk mengambil nilai unik, default 'AWB'
        where (str): Kondisi filter dalam format 'column_name = value', opsional

    Returns:
        set: Set nilai unik dari kolom yang ditentukan
    """

    try:
        df = pd.read_excel(file_path)
        if col_name not in df.columns:
            print(f"File {file_path} tidak memiliki kolom '{col_name}'.")
            return set()
        
        # Apply filter if where is provided
        if where:
            try:
                filter_col, filter_val = where.split(' = ', 1)
                filter_col = filter_col.strip()
                filter_val = filter_val.strip()
                if filter_col in df.columns:
                    df = df[df[filter_col] == filter_val]
                else:
                    print(f"Kolom filter '{filter_col}' tidak ditemukan di file {file_path}.")
                    return set()
            except ValueError:
                print(f"Format where tidak valid: {where}. Gunakan format 'column_name = value'.")
                return set()
        
        unique_values = set(df[col_name].dropna().unique())
        return unique_values
    except Exception as e:
        print(f"Error membaca file {file_path}: {e}")
        return set()
    
def get_csv_files(folder: Path) -> list[Path]:
    """Mengambil semua file CSV dari folder tertentu."""
    return [f for f in folder.glob("*.csv") if f.is_file()]

def ensure_folder(path):
    if not os.path.exists(path):
        os.makedirs(path)

def clear_folder_of_csvs(folder):
    for file in os.listdir(folder):
        if file.endswith(".csv"):
            file_path = os.path.join(folder, file)
            try:
                os.remove(file_path)
            except PermissionError:
                print(f"Warning: Could not delete {file} (file in use), skipping...")
                time.sleep(0.5)
                try:
                    os.remove(file_path)
                except PermissionError:
                    print(f"Warning: Could not delete {file} after retry, continuing...")

def clear_temp_subfolders(folder):
    for item in os.listdir(folder):
        item_path = os.path.join(folder, item)

        if os.path.isdir(item_path):
            try:
                shutil.rmtree(item_path)
                print(f"Deleted folder: {item_path}")
            except PermissionError:
                print(f"Warning: Could not delete {item_path} (in use)")

if __name__ == "__main__":
    get_recent_open_files()